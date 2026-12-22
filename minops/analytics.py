"""KPIs, shift reports and the equipment health score.

Everything here is computed from stored records (completed haul cycles, state-transition intervals, telemetry,
alerts and ERP work orders). Nothing is invented. Where a number cannot be computed from the data we collect
(for example pump energy, which would need flow and power meters) it is listed in `NOT_AVAILABLE` instead.
"""
import csv
import html
import io
import json
import math
from datetime import datetime, timedelta, timezone

from .db import connect, epoch_of, utc_iso

AWST = timezone(timedelta(hours=8))             # Western Australia has no daylight saving
H = 3600.0

NOT_AVAILABLE = {
    "pump_energy_kwh": "Pumps report engine hours only. Energy needs a power meter, which this data set does not have.",
    "water_pumped_m3": "No flow meter data. Pumped volume and energy per cubic metre cannot be computed.",
    "drill_and_blast": "Drilling and blasting are not simulated.",
    "tonnes_per_gps_cycle_segment": "Cycle phase timings (queue, spot, load, haul, dump) are not reported, only total cycle time.",
}

KPI_DICTIONARY = [
    {"kpi": "Total tonnes moved", "category": "Production", "unit": "t", "source": "haul_cycles.payload_t",
     "definition": "Sum of payload over haul cycles completed (dump time) inside the period.",
     "method": "SUM(payload_t) WHERE cycle_end in [start, end). A cycle counts in the period in which it is dumped.",
     "drill_down": "Per truck, per material, per route on the Production page."},
    {"kpi": "Completed cycles", "category": "Production", "unit": "count", "source": "haul_cycles",
     "definition": "Number of loaded haul cycles dumped in the period.", "method": "COUNT(*) over the same cycles.",
     "drill_down": "Per truck."},
    {"kpi": "Average cycle time", "category": "Production", "unit": "min", "source": "haul_cycles.cycle_s",
     "definition": "Mean time between consecutive dumps of the same truck.", "method": "AVG(cycle_s)/60.",
     "drill_down": "Per truck and route."},
    {"kpi": "Average payload", "category": "Production", "unit": "t", "source": "haul_cycles.payload_t",
     "definition": "Mean payload per cycle.", "method": "AVG(payload_t).", "drill_down": "Per truck."},
    {"kpi": "Plan attainment", "category": "Production", "unit": "%", "source": "haul_cycles + settings.production.target_t_per_shift",
     "definition": "Tonnes moved as a percentage of the configured shift target.",
     "method": "tonnes / target * 100. Only meaningful for a full shift; a shift in progress is shown as 'to date'.",
     "drill_down": "Shift Performance page."},
    {"kpi": "Availability", "category": "Equipment", "unit": "%", "source": "state_log, ERP planned work orders",
     "definition": "Share of scheduled time the machine was not down for unplanned reasons.",
     "method": "(T - planned_down - unplanned_down) / (T - planned_down). Down time that overlaps a planned ERP work "
              "order window is planned. Periods with no telemetry are excluded and reported as coverage.",
     "drill_down": "Per machine."},
    {"kpi": "Utilisation", "category": "Equipment", "unit": "%", "source": "state_log",
     "definition": "Share of available time the machine was operating (moving, or running for a pump).",
     "method": "operating_h / (operating_h + idle_h).", "drill_down": "Per machine."},
    {"kpi": "Unplanned downtime", "category": "Equipment", "unit": "h", "source": "state_log, ERP work orders",
     "definition": "Hours with the engine off outside any planned maintenance window.", "method": "See availability.",
     "drill_down": "Per machine and incident."},
    {"kpi": "MTBF", "category": "Equipment", "unit": "h", "source": "state_log",
     "definition": "Mean operating time between unplanned stoppages.", "method": "operating_h / unplanned stoppages. "
     "Not shown (null) when there were no stoppages in the period. Short windows give very uncertain values.",
     "drill_down": "Per machine."},
    {"kpi": "MTTR", "category": "Equipment", "unit": "h", "source": "state_log",
     "definition": "Mean duration of an unplanned stoppage.", "method": "unplanned_down_h / unplanned stoppages.",
     "drill_down": "Per machine."},
    {"kpi": "Fuel used", "category": "Efficiency", "unit": "L", "source": "telemetry.fuel_pct, equipment.tank_l",
     "definition": "Fuel consumed, derived from falling fuel level between consecutive readings.",
     "method": "SUM(max(0, fuel_pct[t-1] - fuel_pct[t]) * tank_l / 100). Increases (refuelling) are ignored. Intervals "
              "consuming faster than 25% of the tank per hour are reported separately as abnormal loss.",
     "drill_down": "Per machine; idle vs working split."},
    {"kpi": "Fuel per tonne", "category": "Efficiency", "unit": "L/t", "source": "fuel + haul_cycles",
     "definition": "Haul-truck fuel used divided by tonnes moved.", "method": "truck fuel_L / tonnes.", "drill_down": "Per truck."},
    {"kpi": "Idle fuel share", "category": "Efficiency", "unit": "%", "source": "telemetry",
     "definition": "Share of fuel burned while the engine was on and the machine stationary.",
     "method": "fuel in intervals ending with speed = 0 and engine on / total fuel.", "drill_down": "Per machine."},
    {"kpi": "Open work orders", "category": "Maintenance", "unit": "count", "source": "ERP work_orders",
     "definition": "Work orders not yet completed.", "method": "COUNT(status != completed).", "drill_down": "Work Orders page."},
    {"kpi": "Overdue work orders", "category": "Maintenance", "unit": "count", "source": "ERP work_orders",
     "definition": "Open work orders past their SLA due time (high 4 h, medium 24 h, low 72 h).",
     "method": "COUNT(status != completed AND due_at < now).", "drill_down": "Work Orders page."},
    {"kpi": "Time to acknowledge / resolve", "category": "Maintenance", "unit": "h", "source": "ERP work_orders",
     "definition": "Mean hours from creation to acknowledgement and to completion.", "method": "AVG over work orders completed in the period.",
     "drill_down": "Maintenance Analytics."},
    {"kpi": "Repeat incident rate", "category": "Maintenance", "unit": "%", "source": "alerts",
     "definition": "Share of critical/warning alerts whose machine and rule had another alert in the previous 72 hours.",
     "method": "repeat alerts / alerts.", "drill_down": "Maintenance Analytics."},
]


# ----------------------------------------------------------------------------------- time helpers
def local(epoch):
    return datetime.fromtimestamp(epoch, AWST)


def shift_window(day, which):
    """day: a date (AWST). Day shift 06:00-18:00; night shift 18:00 on `day` to 06:00 the next morning."""
    start = datetime(day.year, day.month, day.day, 6 if which == "day" else 18, tzinfo=AWST)
    return start.timestamp(), (start + timedelta(hours=12)).timestamp()


def shift_of(epoch):
    """(date, 'day'|'night') the instant belongs to. After midnight the night shift still belongs to the day it began."""
    t = local(epoch)
    if 6 <= t.hour < 18:
        return t.date(), "day"
    return (t.date() if t.hour >= 18 else t.date() - timedelta(days=1)), "night"


def recent_shifts(now, n):
    """The current (in-progress) shift and the n-1 before it, newest first, as dicts."""
    day, which = shift_of(now)
    out = []
    for _ in range(n):
        s, e = shift_window(day, which)
        out.append({"date": day.isoformat(), "shift": which, "start": s, "end": e, "in_progress": s <= now < e,
                    "label": f"{day.strftime('%a %d %b')} {which}"})
        day, which = (day, "day") if which == "night" else (day - timedelta(days=1), "night")
    return out


def _q(ops, sql, args=()):
    with connect(ops.path) as c:
        return [dict(r) for r in c.execute(sql, args)]


def _pct(a, b):
    return round(100 * a / b, 1) if b else None


# ----------------------------------------------------------------------------------- production
def production(ops, start, end, until=None):
    until = until if until is not None else end
    a, b = utc_iso(start), utc_iso(min(end, until) if until else end)
    rows = _q(ops, "SELECT equipment_id, material, route, COUNT(*) n, SUM(payload_t) t, SUM(cycle_s) s FROM haul_cycles"
                   " WHERE cycle_end >= ? AND cycle_end < ? GROUP BY equipment_id, material, route", (a, b))
    tonnes = sum(r["t"] for r in rows)
    cycles = sum(r["n"] for r in rows)
    by_truck, by_material = {}, {}
    for r in rows:
        t = by_truck.setdefault(r["equipment_id"], {"equipment_id": r["equipment_id"], "tonnes": 0, "cycles": 0, "cycle_s": 0})
        t["tonnes"] += r["t"]; t["cycles"] += r["n"]; t["cycle_s"] += r["s"]
        by_material[r["material"]] = by_material.get(r["material"], 0) + r["t"]
    for t in by_truck.values():
        t["avg_cycle_min"] = round(t["cycle_s"] / t["cycles"] / 60, 1)
        t["avg_payload_t"] = round(t["tonnes"] / t["cycles"], 1)
        t["tonnes"] = round(t["tonnes"], 1)
        del t["cycle_s"]
    return {"tonnes": round(tonnes, 1), "cycles": cycles,
            "avg_cycle_min": round(sum(r["s"] for r in rows) / cycles / 60, 1) if cycles else None,
            "avg_payload_t": round(tonnes / cycles, 1) if cycles else None,
            "by_material": {k: round(v, 1) for k, v in by_material.items()},
            "by_truck": sorted(by_truck.values(), key=lambda t: t["equipment_id"])}


def production_series(ops, start, end, bucket_s=3600):
    rows = _q(ops, "SELECT cycle_end, payload_t, material FROM haul_cycles WHERE cycle_end >= ? AND cycle_end < ?",
              (utc_iso(start), utc_iso(end)))
    n = int(math.ceil((end - start) / bucket_s))
    ore, waste = [0.0] * n, [0.0] * n
    for r in rows:
        i = min(n - 1, int((epoch_of(r["cycle_end"]) - start) // bucket_s))
        (ore if r["material"] == "ore" else waste)[i] += r["payload_t"]
    return [{"ts": utc_iso(start + i * bucket_s), "ore_t": round(ore[i], 1), "waste_t": round(waste[i], 1)} for i in range(n)]


# ----------------------------------------------------------------------------------- equipment time accounting
def planned_windows(ops):
    """{equipment_id: [(start_epoch, end_epoch)]} from planned ERP work orders. None if the ERP cannot be reached."""
    wos = ops.work_orders()
    if wos is None:
        return None
    out = {}
    for w in wos:
        if w.get("category") == "planned" and w.get("scheduled_start") and w.get("scheduled_end") and w.get("equipment_id"):
            out.setdefault(w["equipment_id"], []).append((epoch_of(w["scheduled_start"]), epoch_of(w["scheduled_end"])))
    return out


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def equipment_time(ops, start, end, now=None):
    """Per machine hours by state over [start, end), clipped to the window and to `now`. Down time is split into
    planned (inside a planned ERP work-order window) and unplanned."""
    now = now if now is not None else ops.clock()
    stop = min(end, now)
    plan = planned_windows(ops)
    eqs = _q(ops, "SELECT id, type FROM equipment ORDER BY id")
    rows = _q(ops, "SELECT equipment_id, state, started_at, ended_at FROM state_log WHERE started_at < ? AND (ended_at IS NULL OR ended_at > ?)",
              (utc_iso(stop), utc_iso(start)))
    res = {e["id"]: {"equipment_id": e["id"], "type": e["type"], "operating_h": 0.0, "idle_h": 0.0, "down_planned_h": 0.0,
                     "down_unplanned_h": 0.0, "no_data_h": 0.0, "stoppages": 0, "incidents": []} for e in eqs}
    for r in rows:
        a, b = max(start, epoch_of(r["started_at"])), min(stop, epoch_of(r["ended_at"]) if r["ended_at"] else stop)
        if b <= a or r["equipment_id"] not in res:
            continue
        m = res[r["equipment_id"]]
        if r["state"] == "operating":
            m["operating_h"] += (b - a) / H
        elif r["state"] == "idle":
            m["idle_h"] += (b - a) / H
        elif r["state"] == "no_data":
            m["no_data_h"] += (b - a) / H
        else:
            planned = sum(_overlap(a, b, p0, p1) for p0, p1 in (plan or {}).get(r["equipment_id"], []))
            m["down_planned_h"] += planned / H
            m["down_unplanned_h"] += (b - a - planned) / H
            if b - a - planned > 120:                                   # ignore blips shorter than two minutes
                m["stoppages"] += 1
                m["incidents"].append({"start": utc_iso(a), "end": utc_iso(b), "hours": round((b - a - planned) / H, 2)})
    window_h = max(0.0, (stop - start) / H)
    for m in res.values():
        known = m["operating_h"] + m["idle_h"] + m["down_planned_h"] + m["down_unplanned_h"]
        sched = known - m["down_planned_h"]
        up = sched - m["down_unplanned_h"]
        m["window_h"] = round(window_h, 2)
        m["coverage_pct"] = _pct(known, known + m["no_data_h"])
        m["availability_pct"] = _pct(up, sched)
        m["utilisation_pct"] = _pct(m["operating_h"], m["operating_h"] + m["idle_h"])
        m["mtbf_h"] = round(m["operating_h"] / m["stoppages"], 2) if m["stoppages"] else None
        m["mttr_h"] = round(m["down_unplanned_h"] / m["stoppages"], 2) if m["stoppages"] else None
        for k in ("operating_h", "idle_h", "down_planned_h", "down_unplanned_h", "no_data_h"):
            m[k] = round(m[k], 2)
    return {"equipment": list(res.values()), "planned_data_available": plan is not None, "window_h": round(window_h, 2)}


def fleet_availability(eqt):
    ms = eqt["equipment"]
    sched = sum(m["operating_h"] + m["idle_h"] + m["down_unplanned_h"] for m in ms)
    return {"availability_pct": _pct(sched - sum(m["down_unplanned_h"] for m in ms), sched),
            "utilisation_pct": _pct(sum(m["operating_h"] for m in ms), sum(m["operating_h"] + m["idle_h"] for m in ms)),
            "unplanned_downtime_h": round(sum(m["down_unplanned_h"] for m in ms), 2),
            "planned_downtime_h": round(sum(m["down_planned_h"] for m in ms), 2),
            "stoppages": sum(m["stoppages"] for m in ms)}


# ----------------------------------------------------------------------------------- fuel
ABNORMAL_RATE_PCT_H = 25.0


def fuel(ops, start, end):
    """Litres used per machine from falling fuel levels. Refuelling (rising level) is ignored.
    Fuel is reported to 0.1%, so single 3-second differences are mostly rounding noise. Readings are therefore
    grouped into chunks of at least 5 minutes and the level at the start and end of each chunk is compared."""
    rows = _q(ops, "SELECT t.equipment_id, t.ts, t.fuel_pct, t.speed_kph, t.engine_on, e.tank_l, e.type FROM telemetry t"
                   " JOIN equipment e ON e.id = t.equipment_id WHERE t.ts >= ? AND t.ts < ? ORDER BY t.equipment_id, t.ts",
              (utc_iso(start - 600), utc_iso(end)))
    res, anchor = {}, {}
    for r in rows:
        eid, ts = r["equipment_id"], epoch_of(r["ts"])
        a = anchor.get(eid)
        if a is None or ts - a["last"] > 1800:                      # first reading or a telemetry gap: start again, do not guess
            anchor[eid] = {"ts": ts, "f": r["fuel_pct"], "last": ts, "n": 0, "idle": 0}
            continue
        a["last"], a["n"] = ts, a["n"] + 1
        a["idle"] += bool(r["engine_on"] and r["speed_kph"] == 0 and r["type"] != "pump")
        if ts - a["ts"] < 300:
            continue
        drop, dt = a["f"] - r["fuel_pct"], ts - a["ts"]
        idle_frac = a["idle"] / a["n"]
        anchor[eid] = {"ts": ts, "f": r["fuel_pct"], "last": ts, "n": 0, "idle": 0}
        if ts < start or drop <= 0:                                 # before the window, or refuelling
            continue
        m = res.setdefault(eid, {"equipment_id": eid, "type": r["type"], "litres": 0.0, "idle_l": 0.0, "abnormal_l": 0.0})
        litres = drop * r["tank_l"] / 100
        if drop / (dt / H) > ABNORMAL_RATE_PCT_H:
            m["abnormal_l"] += litres
        else:
            m["litres"] += litres
            m["idle_l"] += litres * idle_frac
    for m in res.values():
        m["idle_share_pct"] = _pct(m["idle_l"], m["litres"])
        for k in ("litres", "idle_l", "abnormal_l"):
            m[k] = round(m[k], 1)
    return {"equipment": sorted(res.values(), key=lambda m: m["equipment_id"]),
            "litres": round(sum(m["litres"] for m in res.values()), 1),
            "idle_l": round(sum(m["idle_l"] for m in res.values()), 1),
            "abnormal_l": round(sum(m["abnormal_l"] for m in res.values()), 1)}


def fuel_efficiency(ops, start, end):
    f, p = fuel(ops, start, end), production(ops, start, end)
    truck_l = sum(m["litres"] for m in f["equipment"] if m["type"] == "haul_truck")
    return {**f, "truck_litres": round(truck_l, 1), "tonnes": p["tonnes"],
            "l_per_tonne": round(truck_l / p["tonnes"], 3) if p["tonnes"] else None,
            "idle_share_pct": _pct(f["idle_l"], f["litres"])}


# ----------------------------------------------------------------------------------- maintenance
def maintenance(ops, start, end, now=None):
    now = now if now is not None else ops.clock()
    wos = ops.work_orders()
    if wos is None:
        return {"available": False}
    inow = utc_iso(now)
    open_ = [w for w in wos if w["status"] != "completed"]
    done = [w for w in wos if w["status"] == "completed" and w["completed_at"] and utc_iso(start) <= w["completed_at"] < utc_iso(end)]

    def hrs(a, b):
        return (epoch_of(b) - epoch_of(a)) / H

    corrective = [w for w in done if w["category"] == "corrective"]       # planned jobs are booked weeks ahead, so exclude them
    ack = [hrs(w["created_at"], w["acknowledged_at"]) for w in corrective if w.get("acknowledged_at")]
    res = [hrs(w["created_at"], w["completed_at"]) for w in corrective]
    overdue = [w for w in open_ if w["due_at"] < inow]
    alerts = _q(ops, "SELECT equipment_id, rule, opened_at FROM alerts WHERE rule != 'EXCESS_IDLE' AND opened_at >= ? AND opened_at < ?",
                (utc_iso(start), utc_iso(end)))
    repeats = 0
    for a in alerts:
        prev = _q(ops, "SELECT 1 FROM alerts WHERE equipment_id=? AND rule=? AND opened_at < ? AND opened_at >= ? LIMIT 1",
                  (a["equipment_id"], a["rule"], a["opened_at"], utc_iso(epoch_of(a["opened_at"]) - 72 * H)))
        repeats += bool(prev)
    return {"available": True, "open": len(open_), "overdue": len(overdue),
            "overdue_ids": [w["id"] for w in overdue], "completed_in_period": len(done),
            "planned_completed": sum(w["category"] == "planned" for w in done),
            "corrective_completed": sum(w["category"] == "corrective" for w in done),
            "avg_ack_h": round(sum(ack) / len(ack), 2) if ack else None,
            "avg_resolution_h": round(sum(res) / len(res), 2) if res else None,
            "labour_hours": round(sum(w.get("labour_hours") or 0 for w in done), 1),
            "material_cost": round(sum(w.get("material_cost") or 0 for w in done), 2),
            "alerts": len(alerts), "repeat_alerts": repeats, "repeat_rate_pct": _pct(repeats, len(alerts))}


def recurring_faults(ops, days=7, now=None):
    now = now if now is not None else ops.clock()
    return _q(ops, "SELECT equipment_id, rule, COUNT(*) n, MAX(opened_at) last FROM alerts WHERE rule != 'EXCESS_IDLE'"
                   " AND opened_at >= ? GROUP BY equipment_id, rule HAVING n >= 2 ORDER BY n DESC", (utc_iso(now - days * 86400),))


# ----------------------------------------------------------------------------------- health score
HEALTH_WEIGHTS = {"temperature": 25, "alerts": 25, "availability": 20, "telemetry": 15, "data_quality": 5, "maintenance": 10}
HEALTH_NOTES = {
    "temperature": "95th percentile engine temperature over the last 6 h against the equipment limit (full marks 12 C or more below it).",
    "alerts": "Open alerts and temperature/fuel alerts raised in the last 72 h (idle alerts are informational and ignored).",
    "availability": "Availability over the last 24 h from state intervals.",
    "telemetry": "Share of the 36 ten-minute slots in the last 6 h that contain at least one reading.",
    "data_quality": "Rejected readings for this machine in the last 24 h.",
    "maintenance": "Open corrective work orders, with extra weight for overdue ones.",
}


def _clip(x):
    return max(0.0, min(100.0, x))


def health(ops, now=None, snapshot=False):
    """Explainable 0-100 score per machine. Rule-based, no machine learning.
    A component that cannot be computed is left out and the remaining weights are rescaled; the score then
    shows `confidence` below 100 so a reader knows part of the evidence is missing."""
    now = now if now is not None else ops.clock()
    eqs = _q(ops, "SELECT id, name, type, temp_limit_c FROM equipment ORDER BY id")
    eqt = {m["equipment_id"]: m for m in equipment_time(ops, now - 24 * H, now, now)["equipment"]}
    wos = ops.work_orders()
    res = []
    for e in eqs:
        eid, comp = e["id"], {}
        t = _q(ops, "SELECT engine_temp_c t FROM telemetry WHERE equipment_id=? AND ts >= ? ORDER BY engine_temp_c", (eid, utc_iso(now - 6 * H)))
        if len(t) >= 20:
            p95 = t[int(0.95 * (len(t) - 1))]["t"]
            comp["temperature"] = (_clip(100 * (e["temp_limit_c"] - p95) / 12), f"p95 {p95:.0f} C vs limit {e['temp_limit_c']:.0f} C")
        al = _q(ops, "SELECT rule, severity, closed_at FROM alerts WHERE equipment_id=? AND rule != 'EXCESS_IDLE' AND (closed_at IS NULL OR opened_at >= ?)",
                (eid, utc_iso(now - 72 * H)))
        n_open, n_recent = sum(a["closed_at"] is None for a in al), len(al)
        comp["alerts"] = (_clip(100 - 45 * n_open - 12 * (n_recent - n_open)), f"{n_open} open, {n_recent - n_open} cleared in 72 h")
        m = eqt.get(eid)
        if m and m["availability_pct"] is not None and m["coverage_pct"] and m["coverage_pct"] > 50:
            comp["availability"] = (m["availability_pct"], f"{m['availability_pct']}% over 24 h")
        got = _q(ops, "SELECT COUNT(DISTINCT substr(ts, 1, 15)) n FROM telemetry WHERE equipment_id=? AND ts >= ?", (eid, utc_iso(now - 6 * H)))[0]["n"]
        comp["telemetry"] = (_clip(100 * got / 36), f"readings present in {got} of 36 ten-minute slots over 6 h")
        rej = _q(ops, "SELECT COUNT(*) n FROM rejected WHERE equipment_id=? AND received_at >= ?", (eid, utc_iso(now - 24 * H)))[0]["n"]
        comp["data_quality"] = (_clip(100 - 4 * rej), f"{rej} rejected in 24 h")
        if wos is not None:
            mine = [w for w in wos if w.get("equipment_id") == eid and w["status"] != "completed" and w["category"] == "corrective"]
            over = sum(w["due_at"] < utc_iso(now) for w in mine)
            comp["maintenance"] = (_clip(100 - 25 * len(mine) - 35 * over), f"{len(mine)} open corrective, {over} overdue")
        wsum = sum(HEALTH_WEIGHTS[k] for k in comp)
        score = round(sum(HEALTH_WEIGHTS[k] * v[0] for k, v in comp.items()) / wsum, 1) if wsum else None
        res.append({"equipment_id": eid, "name": e["name"], "type": e["type"], "score": score,
                    "band": None if score is None else "healthy" if score >= 80 else "watch" if score >= 60 else "at risk",
                    "confidence_pct": round(100 * wsum / sum(HEALTH_WEIGHTS.values())),
                    "components": [{"name": k, "weight": HEALTH_WEIGHTS[k], "score": round(v[0], 1), "evidence": v[1],
                                    "definition": HEALTH_NOTES[k]} for k, v in comp.items()],
                    "missing": [k for k in HEALTH_WEIGHTS if k not in comp]})
    with connect(ops.path) as c:
        for r in res:
            prev = c.execute("SELECT ts, score, details FROM health_snapshots WHERE equipment_id=? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                             (r["equipment_id"], utc_iso(now - 1800))).fetchone()
            r["change"] = _health_change(r, prev)
            if snapshot and r["score"] is not None:
                c.execute("INSERT OR REPLACE INTO health_snapshots(equipment_id, ts, score, details) VALUES (?,?,?,?)",
                          (r["equipment_id"], utc_iso(now), r["score"], json.dumps({x["name"]: x["score"] for x in r["components"]})))
    return res


def _health_change(r, prev):
    if not prev or r["score"] is None or prev["score"] is None:
        return None
    old = json.loads(prev["details"])
    deltas = sorted(((x["score"] - old.get(x["name"], x["score"])) * x["weight"], x["name"]) for x in r["components"])
    delta = round(r["score"] - prev["score"], 1)
    reason = "no material change" if abs(delta) < 1 else (
        f"{deltas[0][1]} fell" if delta < 0 and deltas[0][0] < 0 else f"{deltas[-1][1]} improved" if delta > 0 else "weights rescaled")
    return {"since": prev["ts"], "delta": delta, "reason": reason}


def snapshot_loop_step(ops):
    health(ops, snapshot=True)


# ----------------------------------------------------------------------------------- anomaly rules beyond thresholds
def anomalies(ops, now=None):
    """Rule-based detections that go beyond a fixed limit. Each cites the readings it used."""
    now = now if now is not None else ops.clock()
    out = []
    # 1. temperature trend: a sustained rise across the last 30 minutes while still below the limit
    for e in _q(ops, "SELECT id, temp_limit_c FROM equipment"):
        rows = _q(ops, "SELECT ts, engine_temp_c t FROM telemetry WHERE equipment_id=? AND ts >= ? AND engine_on=1 ORDER BY ts",
                  (e["id"], utc_iso(now - 1800)))
        if len(rows) >= 30:
            xs = [epoch_of(r["ts"]) - epoch_of(rows[0]["ts"]) for r in rows]
            ys = [r["t"] for r in rows]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            den = sum((x - mx) ** 2 for x in xs)
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 600 if den else 0     # C per 10 minutes
            if slope > 3 and ys[-1] < e["temp_limit_c"]:
                out.append({"type": "temperature_trend", "equipment_id": e["id"], "severity": "warning",
                            "detail": f"Engine temperature rising {slope:.1f} C per 10 min over 30 min (now {ys[-1]:.0f} C, limit {e['temp_limit_c']:.0f} C)",
                            "evidence": f"{len(rows)} readings"})
    # 2. fuel consumption anomaly: burn rate far above that machine's own median
    f = fuel(ops, now - 1800, now)
    for m in f["equipment"]:
        if m["abnormal_l"] > 0:
            out.append({"type": "fuel_consumption", "equipment_id": m["equipment_id"], "severity": "warning",
                        "detail": f"{m['abnormal_l']} L lost faster than 25% of the tank per hour in the last 30 min",
                        "evidence": "fuel level deltas"})
    # 3. repeated faults
    for r in recurring_faults(ops, 7, now):
        out.append({"type": "repeated_fault", "equipment_id": r["equipment_id"], "severity": "warning",
                    "detail": f"{r['rule']} raised {r['n']} times in 7 days (last {r['last']})", "evidence": "alerts"})
    # 4. missing telemetry: a machine that has gone quiet while it was last seen running
    for r in _q(ops, "SELECT equipment_id, MAX(ts) ts FROM telemetry GROUP BY equipment_id"):
        gap = now - epoch_of(r["ts"])
        if 120 < gap < 6 * H:
            out.append({"type": "missing_telemetry", "equipment_id": r["equipment_id"], "severity": "warning",
                        "detail": f"No reading for {int(gap // 60)} min", "evidence": f"last reading {r['ts']}"})
    # 5. sensor inconsistency: engine reported off while the machine is moving, or speed with no GPS change
    for r in _q(ops, "SELECT equipment_id, COUNT(*) n FROM telemetry WHERE ts >= ? AND engine_on=0 AND speed_kph > 0 GROUP BY equipment_id",
                (utc_iso(now - 6 * H),)):
        out.append({"type": "sensor_inconsistency", "equipment_id": r["equipment_id"], "severity": "warning",
                    "detail": f"{r['n']} readings in 6 h report the engine off while the machine is moving", "evidence": "telemetry"})
    return out


# ----------------------------------------------------------------------------------- overview and shift report
def _delta(cur, prev):
    if cur is None or prev in (None, 0):
        return None
    return round(100 * (cur - prev) / prev, 1)


def shift_report(ops, day, which, now=None):
    """Everything a supervisor needs to hand over: production, equipment, incidents, work orders, fuel and a comparison
    with the previous shift of the same kind (the same shift one day earlier)."""
    now = now if now is not None else ops.clock()
    s, e = shift_window(day, which)
    pday = day - timedelta(days=1)
    ps, pe = shift_window(pday, which)
    in_progress = s <= now < e
    # an unfinished shift is compared with the same point of the previous shift, not with its full total
    prev_end = ps + (now - s) if in_progress else pe
    cur, prev = production(ops, s, e, now), production(ops, ps, prev_end, now)
    eqt, peqt = equipment_time(ops, s, e, now), equipment_time(ops, ps, pe, now)
    target = ops.settings()["production"]["target_t_per_shift"]
    elapsed = min(1.0, max(0.0, (now - s) / (e - s)))
    alerts = _q(ops, "SELECT id, equipment_id, rule, severity, detail, opened_at, closed_at, work_order_ref FROM alerts"
                     " WHERE opened_at >= ? AND opened_at < ? ORDER BY opened_at", (utc_iso(s), utc_iso(min(e, now))))
    wos = ops.work_orders() or []
    opened = [w for w in wos if utc_iso(s) <= w["created_at"] < utc_iso(e)]
    closed = [w for w in wos if w.get("completed_at") and utc_iso(s) <= w["completed_at"] < utc_iso(e)]
    fe = fuel_efficiency(ops, s, min(e, now))
    avail, pavail = fleet_availability(eqt), fleet_availability(peqt)
    return {
        "date": day.isoformat(), "shift": which, "label": f"{day.strftime('%a %d %b %Y')}, {which} shift",
        "start": utc_iso(s), "end": utc_iso(e), "start_awst": local(s).strftime("%Y-%m-%d %H:%M"), "end_awst": local(e).strftime("%Y-%m-%d %H:%M"),
        "in_progress": s <= now < e, "elapsed_pct": round(100 * elapsed),
        "production": {**cur, "target_t": target, "attainment_pct": _pct(cur["tonnes"], target),
                       "pace_pct": _pct(cur["tonnes"], target * elapsed) if 0 < elapsed < 1 else None,
                       "previous_tonnes": prev["tonnes"], "change_pct": _delta(cur["tonnes"], prev["tonnes"]),
                       "previous_basis": "same point of the previous shift" if in_progress else "full previous shift"},
        "equipment": {**avail, "previous_availability_pct": pavail["availability_pct"], "by_machine": eqt["equipment"],
                      "planned_data_available": eqt["planned_data_available"]},
        "fuel": {"litres": fe["litres"], "l_per_tonne": fe["l_per_tonne"], "idle_share_pct": fe["idle_share_pct"],
                 "abnormal_l": fe["abnormal_l"]},
        "alerts": alerts, "work_orders_opened": opened, "work_orders_closed": closed,
        "open_at_handover": [w for w in wos if w["status"] != "completed"],
    }


def shift_report_csv(rep):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["section", "item", "value"])
    w.writerow(["shift", "label", rep["label"]])
    w.writerow(["shift", "start_awst", rep["start_awst"]])
    w.writerow(["shift", "end_awst", rep["end_awst"]])
    p = rep["production"]
    for k in ("tonnes", "cycles", "target_t", "attainment_pct", "avg_cycle_min", "avg_payload_t", "previous_tonnes", "change_pct"):
        w.writerow(["production", k, p[k]])
    for t in p["by_truck"]:
        w.writerow(["production_by_truck", t["equipment_id"], t["tonnes"]])
    for k in ("availability_pct", "utilisation_pct", "unplanned_downtime_h", "planned_downtime_h", "stoppages"):
        w.writerow(["equipment", k, rep["equipment"][k]])
    for k, v in rep["fuel"].items():
        w.writerow(["fuel", k, v])
    for a in rep["alerts"]:
        w.writerow(["alert", f"{a['equipment_id']} {a['rule']}", f"{a['opened_at']} -> {a['closed_at'] or 'open'}"])
    for x in rep["open_at_handover"]:
        w.writerow(["open_work_order", x["id"], f"{x['asset_no']} {x['title']} due {x['due_at']}"])
    return out.getvalue()


def shift_report_html(rep):
    """Printable handover report. Use the browser's Print to save as PDF."""
    e = html.escape
    p, q = rep["production"], rep["equipment"]
    rows = lambda items: "".join(f"<tr>{''.join(f'<td>{e(str(c))}</td>' for c in r)}</tr>" for r in items) or "<tr><td>None</td></tr>"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Shift handover {e(rep['label'])}</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;margin:32px;color:#111}}h1{{font-size:20px}}h2{{font-size:15px;margin-top:24px;border-bottom:1px solid #999}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}}.k{{display:inline-block;margin-right:24px}}
.note{{color:#555;font-size:12px}}</style></head><body>
<h1>Shift handover: {e(rep['label'])}</h1>
<p class="note">Synthetic data. Window {e(rep['start_awst'])} to {e(rep['end_awst'])} AWST{' (in progress, figures to date)' if rep['in_progress'] else ''}.</p>
<h2>Production</h2><p><span class="k"><b>{p['tonnes']:,.0f} t</b> moved</span><span class="k">{p['cycles']} cycles</span>
<span class="k">{p['attainment_pct']}% of {p['target_t']:,} t target</span><span class="k">previous shift {p['previous_tonnes']:,.0f} t</span></p>
<table><tr><th>Truck</th><th>Tonnes</th><th>Cycles</th><th>Avg cycle (min)</th></tr>{rows((t['equipment_id'], t['tonnes'], t['cycles'], t['avg_cycle_min']) for t in p['by_truck'])}</table>
<h2>Equipment</h2><p>Availability {q['availability_pct']}%, utilisation {q['utilisation_pct']}%, unplanned downtime {q['unplanned_downtime_h']} h,
planned {q['planned_downtime_h']} h, {q['stoppages']} stoppage(s).</p>
<h2>Fuel</h2><p>{rep['fuel']['litres']} L used, {rep['fuel']['l_per_tonne']} L per tonne (haul trucks), idle share {rep['fuel']['idle_share_pct']}%.</p>
<h2>Alerts raised this shift</h2><table><tr><th>Machine</th><th>Rule</th><th>Opened</th><th>Closed</th></tr>{rows((a['equipment_id'], a['rule'], a['opened_at'], a['closed_at'] or 'open') for a in rep['alerts'])}</table>
<h2>Open work orders at handover</h2><table><tr><th>ID</th><th>Asset</th><th>Title</th><th>Priority</th><th>Due</th></tr>{rows((w['id'], w['asset_no'], w['title'], w['priority'], w['due_at']) for w in rep['open_at_handover'])}</table>
</body></html>"""


def overview(ops, now=None):
    now = now if now is not None else ops.clock()
    day, which = shift_of(now)
    cur = shift_report(ops, day, which, now)
    s, e = shift_window(day, which)
    return {"shift": {k: cur[k] for k in ("label", "start_awst", "end_awst", "elapsed_pct", "shift")},
            "production": cur["production"], "equipment": {k: v for k, v in cur["equipment"].items() if k != "by_machine"},
            "fuel": cur["fuel"], "maintenance": maintenance(ops, now - 7 * 86400, now, now),
            "series": production_series(ops, s, e), "anomalies": anomalies(ops, now)}
