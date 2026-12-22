"""Star-schema export for Power BI / Microsoft Fabric.

Dimensions : dim_equipment, dim_date, dim_rule
Facts      : fact_telemetry, fact_alert, fact_work_order, fact_rejected_reading
Every fact row carries integer surrogate keys that exist in the matching dimension.
"""
import csv
import io
from datetime import datetime, timezone

from .ops import RULES, parse_ts


def _date_key(ts):
    return int(ts[:4] + ts[5:7] + ts[8:10]) if ts else None


def _hours_between(a, b):
    if not a or not b:
        return None
    return round((parse_ts(b) - parse_ts(a)).total_seconds() / 3600, 3)


def build(ops):
    """Returns {table_name: (columns, rows)}."""
    eq = ops._rows("SELECT * FROM equipment ORDER BY id")
    eq_key = {e["id"]: i + 1 for i, e in enumerate(eq)}
    asset_key = {e["erp_asset_no"]: eq_key[e["id"]] for e in eq}
    rule_key = {r: i + 1 for i, r in enumerate(sorted(RULES))}

    tel = ops._rows("SELECT * FROM telemetry ORDER BY ts, id")
    alerts = ops._rows("SELECT * FROM alerts ORDER BY id")
    rej = ops._rows("SELECT * FROM rejected ORDER BY id")
    wos = ops.work_orders() or []
    alert_of_wo = {a["work_order_ref"]: a for a in alerts if a["work_order_ref"]}

    dates = set()
    for ts in [t["ts"] for t in tel] + [a["opened_at"] for a in alerts] + [w["created_at"] for w in wos] + [r["received_at"] for r in rej]:
        dates.add(_date_key(ts))
    dates.discard(None)

    out = {}
    out["dim_equipment"] = (
        ["equipment_key", "equipment_id", "name", "type", "site", "erp_asset_no", "temp_limit_c", "fuel_low_pct"],
        [[eq_key[e["id"]], e["id"], e["name"], e["type"], e["site"], e["erp_asset_no"], e["temp_limit_c"], e["fuel_low_pct"]] for e in eq])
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
         "hours_to_complete", "priority", "status", "title"],
        [[w["id"], asset_key.get(w["asset_no"]),
          rule_key.get(alert_of_wo[w["id"]]["rule"]) if w["id"] in alert_of_wo else None,
          alert_of_wo[w["id"]]["id"] if w["id"] in alert_of_wo else None,
          _date_key(w["created_at"]), w["created_at"], w["completed_at"],
          _hours_between(w["created_at"], w["completed_at"]), w["priority"], w["status"], w["title"]] for w in wos])
    out["fact_rejected_reading"] = (
        ["rejected_id", "equipment_key", "date_key", "received_at", "reason"],
        [[r["id"], eq_key.get(r["equipment_id"]), _date_key(r["received_at"]), r["received_at"], r["reason"]] for r in rej])
    return out


def to_csv(columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    w.writerows(rows)
    return buf.getvalue()


def write_all(ops, folder):
    import os
    os.makedirs(folder, exist_ok=True)
    tables = build(ops)
    for name, (cols, rows) in tables.items():
        with open(os.path.join(folder, name + ".csv"), "w", newline="") as f:
            f.write(to_csv(cols, rows))
    return {n: len(r) for n, (_, r) in tables.items()}
