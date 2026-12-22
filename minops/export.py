"""Star-schema export for Power BI / Microsoft Fabric.

Dimensions : dim_equipment, dim_date, dim_rule, dim_shift, dim_equipment_type, dim_material
Facts      : fact_telemetry, fact_alert, fact_work_order, fact_rejected_reading, fact_production,
             fact_equipment_state, fact_fuel_shift, fact_maintenance_cost, fact_integration_event
Checks     : export_reconciliation (source vs export counts and totals), kpi_dictionary

Grain of each fact table:
  fact_telemetry          one accepted reading per machine per timestamp
  fact_alert              one alert (a rule breach with hysteresis)
  fact_work_order         one ERP work order
  fact_rejected_reading   one rejected ingestion attempt
  fact_production         one completed loaded haul cycle (a dump)
  fact_equipment_state    one continuous interval in one state (operating, idle, down, no_data); down is split planned / unplanned
  fact_fuel_shift         one machine in one shift (derived litres; see KPI dictionary for the method)
  fact_maintenance_cost   one completed ERP work order (labour hours recorded, labour cost calculated, material cost recorded)
  fact_integration_event  one step in the alert-to-work-order timeline, keyed by correlation id

Every fact row carries integer surrogate keys that exist in the matching dimension. Date keys are UTC unless the column is
named local_*, which is the Western Australian (AWST, UTC+8) calendar date. `build(ops, since=...)` limits facts to rows
changed at or after `since` (UTC ISO timestamp) for incremental loads; load them as an upsert on each table's id column.
"""
import csv
import io
from datetime import datetime, timedelta, timezone

from . import analytics as A
from .db import epoch_of, utc_iso
from .ops import RULES, TYPE_LABEL, parse_ts


def _date_key(ts):
    return int(ts[:4] + ts[5:7] + ts[8:10]) if ts else None


def _local_date_key(ts):
    if not ts:
        return None
    d = A.local(epoch_of(ts[:19] + "Z"))
    return d.year * 10000 + d.month * 100 + d.day


def _hours_between(a, b):
    if not a or not b:
        return None
    return round((parse_ts(b) - parse_ts(a)).total_seconds() / 3600, 3)


def build(ops, since=None):
    """Returns {table_name: (columns, rows)}. With `since`, fact tables hold only rows changed at or after it."""
    eq = ops._rows("SELECT * FROM equipment ORDER BY id")
    eq_key = {e["id"]: i + 1 for i, e in enumerate(eq)}
    asset_key = {e["erp_asset_no"]: eq_key[e["id"]] for e in eq}
    rule_key = {r: i + 1 for i, r in enumerate(sorted(RULES))}
    type_key = {t: i + 1 for i, t in enumerate(sorted(TYPE_LABEL))}
    mat_key = {"ore": 1, "waste": 2}

    lo = since or ""
    tel = ops._rows("SELECT * FROM telemetry WHERE ts >= ? ORDER BY ts, id", (lo,))
    alerts = ops._rows("SELECT * FROM alerts WHERE opened_at >= ? OR COALESCE(closed_at, '9') >= ? ORDER BY id", (lo, lo))
    rej = ops._rows("SELECT * FROM rejected WHERE received_at >= ? ORDER BY id", (lo,))
    wos = [w for w in (ops.work_orders() or []) if w["created_at"] >= lo or (w["completed_at"] or "") >= lo]
    cycles = ops._rows("SELECT * FROM haul_cycles WHERE cycle_end >= ? ORDER BY cycle_end, id", (lo,))
    states = ops._rows("SELECT * FROM state_log WHERE started_at >= ? OR ended_at IS NULL OR ended_at >= ? ORDER BY id", (lo, lo))
    ievents = ops._rows("SELECT * FROM integration_events WHERE at >= ? ORDER BY id", (lo,))
    alert_of_wo = {a["work_order_ref"]: a for a in alerts if a["work_order_ref"]}

    dates = set()
    for ts in ([t["ts"] for t in tel] + [a["opened_at"] for a in alerts] + [w["created_at"] for w in wos] + [r["received_at"] for r in rej]
               + [c["cycle_end"] for c in cycles] + [x["started_at"] for x in states] + [x["at"][:19] + "Z" for x in ievents]):
        dates.add(_date_key(ts))
        dates.add(_local_date_key(ts))
    dates.discard(None)

    out = {}
    out["dim_equipment"] = (
        ["equipment_key", "equipment_id", "name", "type", "site", "erp_asset_no", "temp_limit_c", "fuel_low_pct",
         "equipment_type_key", "commissioned_on", "tank_l", "payload_t"],
        [[eq_key[e["id"]], e["id"], e["name"], e["type"], e["site"], e["erp_asset_no"], e["temp_limit_c"], e["fuel_low_pct"],
          type_key[e["type"]], e["commissioned_on"], e["tank_l"], e["payload_t"]] for e in eq])
    rows = []
    for k in sorted(dates):
        d = datetime(k // 10000, k // 100 % 100, k % 100, tzinfo=timezone.utc)
        rows.append([k, d.strftime("%Y-%m-%d"), d.year, d.month, d.strftime("%B"), d.day, d.strftime("%A"), int(d.weekday() >= 5)])
    out["dim_date"] = (["date_key", "date", "year", "month_number", "month_name", "day", "weekday", "is_weekend"], rows)
    out["dim_rule"] = (
        ["rule_key", "rule", "severity", "creates_work_order", "description"],
        [[rule_key[r], r, s["severity"], int(s["work_order"]), s["description"]] for r, s in sorted(RULES.items())])
    out["fact_telemetry"] = (
        ["telemetry_id", "equipment_key", "date_key", "hour", "ts", "engine_temp_c", "fuel_pct", "engine_hours",
         "speed_kph", "engine_on", "lat", "lon"],
        [[t["id"], eq_key[t["equipment_id"]], _date_key(t["ts"]), int(t["ts"][11:13]), t["ts"], t["engine_temp_c"],
          t["fuel_pct"], t["engine_hours"], t["speed_kph"], t["engine_on"], t["lat"], t["lon"]] for t in tel])
    out["fact_alert"] = (
        ["alert_id", "equipment_key", "rule_key", "opened_date_key", "opened_at", "closed_at", "duration_hours",
         "is_open", "severity", "work_order_id"],
        [[a["id"], eq_key[a["equipment_id"]], rule_key[a["rule"]], _date_key(a["opened_at"]), a["opened_at"],
          a["closed_at"], _hours_between(a["opened_at"], a["closed_at"]), int(a["closed_at"] is None),
          a["severity"], a["work_order_ref"]] for a in alerts])
    out["fact_work_order"] = (
        ["work_order_id", "equipment_key", "rule_key", "alert_id", "created_date_key", "created_at", "completed_at",
         "hours_to_complete", "priority", "status", "title", "category", "due_at", "acknowledged_at", "labour_hours", "material_cost"],
        [[w["id"], asset_key.get(w["asset_no"]),
          rule_key.get(alert_of_wo[w["id"]]["rule"]) if w["id"] in alert_of_wo else None,
          alert_of_wo[w["id"]]["id"] if w["id"] in alert_of_wo else None,
          _date_key(w["created_at"]), w["created_at"], w["completed_at"],
          _hours_between(w["created_at"], w["completed_at"]), w["priority"], w["status"], w["title"], w["category"], w["due_at"],
          w["acknowledged_at"], w["labour_hours"], w["material_cost"]] for w in wos])
    out["fact_rejected_reading"] = (
        ["rejected_id", "equipment_key", "date_key", "received_at", "reason"],
        [[r["id"], eq_key.get(r["equipment_id"]), _date_key(r["received_at"]), r["received_at"], r["reason"]] for r in rej])
    out.update(_extra_tables(ops, since, eq, eq_key, asset_key, type_key, mat_key, cycles, states, ievents, wos))
    out["export_reconciliation"] = _reconciliation(ops, out, since)
    out["kpi_dictionary"] = (["kpi", "category", "unit", "source", "definition", "method"],
                             [[k["kpi"], k["category"], k["unit"], k["source"], k["definition"], k["method"]] for k in A.KPI_DICTIONARY])
    return out


def _extra_tables(ops, since, eq, eq_key, asset_key, type_key, mat_key, cycles, states, ievents, wos):
    out = {}
    out["dim_equipment_type"] = (
        ["equipment_type_key", "type", "label", "is_mobile", "has_idle_rule"],
        [[type_key[t], t, TYPE_LABEL[t], int(t != "pump"), int(t != "pump")] for t in sorted(TYPE_LABEL)])
    out["dim_material"] = (["material_key", "material"], [[1, "ore"], [2, "waste"]])
    out["dim_shift"] = (["shift_key", "shift", "start_awst", "end_awst", "hours"],
                        [[1, "day", "06:00", "18:00", 12], [2, "night", "18:00", "06:00", 12]])

    prod = []
    for c in cycles:
        t = epoch_of(c["cycle_end"])
        day, which = A.shift_of(t)
        prod.append([c["id"], eq_key[c["equipment_id"]], _date_key(c["cycle_end"]), _local_date_key(c["cycle_end"]),
                     day.year * 10000 + day.month * 100 + day.day, 1 if which == "day" else 2, mat_key[c["material"]],
                     c["cycle_end"], round(c["cycle_s"] / 60, 2), c["payload_t"], c["route"]])
    out["fact_production"] = (["cycle_id", "equipment_key", "date_key", "local_date_key", "shift_date_key", "shift_key", "material_key",
                               "cycle_end", "cycle_min", "payload_t", "route"], prod)

    plan = A.planned_windows(ops) or {}
    now = ops.clock()
    st = []
    for s_ in states:
        a, b = epoch_of(s_["started_at"]), epoch_of(s_["ended_at"]) if s_["ended_at"] else now
        planned = sum(max(0.0, min(b, p1) - max(a, p0)) for p0, p1 in plan.get(s_["equipment_id"], [])) if s_["state"] == "down" else 0.0
        st.append([s_["id"], eq_key[s_["equipment_id"]], _date_key(s_["started_at"]), _local_date_key(s_["started_at"]), s_["state"],
                   s_["started_at"], s_["ended_at"], round((b - a) / 3600, 4), round(planned / 3600, 4), round((b - a - planned) / 3600, 4) if s_["state"] == "down" else 0,
                   int(s_["ended_at"] is None)])
    out["fact_equipment_state"] = (["state_interval_id", "equipment_key", "date_key", "local_date_key", "state", "started_at", "ended_at",
                                    "duration_h", "planned_down_h", "unplanned_down_h", "is_open"], st)

    rng = ops._rows("SELECT MIN(ts) a, MAX(ts) b FROM telemetry")[0]
    fuel_rows = []
    if rng["a"]:
        day, which = A.shift_of(max(epoch_of(rng["a"]), epoch_of(since) if since else 0))
        stop = min(epoch_of(rng["b"]), ops.clock())
        while True:
            s0, e0 = A.shift_window(day, which)
            if s0 > stop:
                break
            for m in A.fuel(ops, s0, min(e0, stop + 1))["equipment"]:
                fuel_rows.append([f'{day.isoformat()}-{which}-{m["equipment_id"]}', eq_key[m["equipment_id"]], day.year * 10000 + day.month * 100 + day.day,
                                  1 if which == "day" else 2, m["litres"], m["idle_l"], m["abnormal_l"]])
            day, which = (day, "night") if which == "day" else (day + timedelta(days=1), "day")
    out["fact_fuel_shift"] = (["fuel_shift_id", "equipment_key", "shift_date_key", "shift_key", "litres", "idle_litres", "abnormal_loss_litres"], fuel_rows)

    fin = ops.settings()["finance"]
    out["fact_maintenance_cost"] = (
        ["work_order_id", "equipment_key", "completed_date_key", "category", "labour_hours", "labour_cost_calculated", "material_cost_recorded", "total_cost"],
        [[w["id"], asset_key.get(w["asset_no"]), _date_key(w["completed_at"]), w["category"], w["labour_hours"] or 0,
          round((w["labour_hours"] or 0) * fin["labour_rate_per_h"], 2), w["material_cost"] or 0,
          round((w["labour_hours"] or 0) * fin["labour_rate_per_h"] + (w["material_cost"] or 0), 2)] for w in wos if w["status"] == "completed"])
    out["fact_integration_event"] = (
        ["event_id", "correlation_id", "alert_id", "date_key", "step", "status", "at", "detail"],
        [[e["id"], e["correlation_id"], e["alert_id"], _date_key(e["at"]), e["step"], e["status"], e["at"], e["detail"]] for e in ievents])
    return out


def _reconciliation(ops, tables, since):
    """Compare what the source holds with what was exported. Any FAIL means the extract is not safe to load."""
    rows, lo = [], since or ""
    one = lambda sql, a=(): ops._rows(sql, a)[0]["n"]

    def check(name, src, exp, tol=0.0):
        rows.append([name, src, exp, "PASS" if abs((src or 0) - (exp or 0)) <= tol else "FAIL"])
    check("telemetry rows", one("SELECT COUNT(*) n FROM telemetry WHERE ts >= ?", (lo,)), len(tables["fact_telemetry"][1]))
    check("haul cycles", one("SELECT COUNT(*) n FROM haul_cycles WHERE cycle_end >= ?", (lo,)), len(tables["fact_production"][1]))
    check("payload tonnes", round(ops._rows("SELECT COALESCE(SUM(payload_t),0) n FROM haul_cycles WHERE cycle_end >= ?", (lo,))[0]["n"], 1),
          round(sum(r[9] for r in tables["fact_production"][1]), 1), 0.05)
    check("rejected rows", one("SELECT COUNT(*) n FROM rejected WHERE received_at >= ?", (lo,)), len(tables["fact_rejected_reading"][1]))
    check("integration events", one("SELECT COUNT(*) n FROM integration_events WHERE at >= ?", (lo,)), len(tables["fact_integration_event"][1]))
    check("state intervals", one("SELECT COUNT(*) n FROM state_log WHERE started_at >= ? OR ended_at IS NULL OR ended_at >= ?", (lo, lo)), len(tables["fact_equipment_state"][1]))
    # referential integrity: every key in a fact exists in its dimension
    dim_keys = {"equipment_key": {r[0] for r in tables["dim_equipment"][1]}, "date_key": {r[0] for r in tables["dim_date"][1]},
                "rule_key": {r[0] for r in tables["dim_rule"][1]}, "shift_key": {r[0] for r in tables["dim_shift"][1]},
                "material_key": {r[0] for r in tables["dim_material"][1]}}
    orphans = 0
    for name, (cols, data) in tables.items():
        if not name.startswith("fact_"):
            continue
        for ci, col in enumerate(cols):
            dk = "date_key" if col.endswith("date_key") else col
            if dk in dim_keys:
                orphans += sum(1 for r in data if r[ci] is not None and r[ci] not in dim_keys[dk])
    check("foreign keys without a dimension row", 0, orphans)
    return (["check", "source_value", "export_value", "result"], rows)


def to_csv(columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    w.writerows(rows)
    return buf.getvalue()


def write_all(ops, folder, since=None):
    import json
    import os
    os.makedirs(folder, exist_ok=True)
    tables = build(ops, since)
    for name, (cols, rows) in tables.items():
        with open(os.path.join(folder, name + ".csv"), "w", newline="") as f:
            f.write(to_csv(cols, rows))
    counts = {n: len(r) for n, (_, r) in tables.items()}
    failed = [r[0] for r in tables["export_reconciliation"][1] if r[3] != "PASS"]
    with open(os.path.join(folder, "manifest.json"), "w") as f:
        json.dump({"generated_at": utc_iso(ops.clock()), "incremental_since": since, "row_counts": counts,
                   "reconciliation_failures": failed, "synthetic_data": True}, f, indent=2)
    return counts
