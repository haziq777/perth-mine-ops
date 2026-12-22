"""Financial impact analysis. All amounts are AUD and synthetic.

Every figure carries a basis so nobody mistakes an assumption for a fact:
  recorded     read straight from a system of record (ERP material cost, labour hours)
  calculated   a record multiplied by a configured assumption (litres x fuel price, hours x labour rate)
  estimated    a modelled figure that depends on judgement (deferred production)
  hypothetical the result of a what-if scenario

Cost categories are disjoint so nothing is counted twice:
  fuel         litres derived from telemetry x fuel price
  maintenance  ERP labour hours x labour rate + ERP material cost
  operating    operating hours x a per-hour rate that EXCLUDES fuel and maintenance (operator, tyres, wear, site overheads)
Deferred production is shown beside the costs and is never added to them, and it is never presented as lost revenue:
the tonnes may be recovered later, so it is an exposure, not a loss.
"""
from . import analytics as A

MIN_BASELINE_H = 2.0          # a per-truck rate needs at least this many operating hours behind it

BASES = {
    "recorded": "Read from a system of record.",
    "calculated": "A recorded quantity multiplied by a configured assumption.",
    "estimated": "A modelled figure that depends on judgement.",
    "hypothetical": "The outcome of a what-if scenario. Not a forecast.",
}


def _fig(value, basis, note=""):
    return {"value": None if value is None else round(value, 2), "basis": basis, "note": note}


def costs(ops, start, end, now=None):
    now = now if now is not None else ops.clock()
    stop = min(end, now)
    fin = ops.settings()["finance"]
    fe = A.fuel(ops, start, stop)
    eqt = A.equipment_time(ops, start, stop, now)
    wos = ops.work_orders() or []
    from .db import utc_iso
    done = [w for w in wos if w.get("completed_at") and utc_iso(start) <= w["completed_at"] < utc_iso(stop)]
    labour_h = sum(w.get("labour_hours") or 0 for w in done)
    material = sum(w.get("material_cost") or 0 for w in done)
    rate = fin["operating_cost_per_h"]
    op_cost = sum((m["operating_h"] + m["idle_h"]) * rate.get(m["type"], 0) for m in eqt["equipment"])
    fuel_cost = fe["litres"] * fin["fuel_price_per_l"]
    maint_labour = labour_h * fin["labour_rate_per_h"]
    days = max(1e-9, (stop - start) / 86400)
    budget = {k: v * days for k, v in fin["budget_per_day"].items()}
    actual = {"fuel": fuel_cost, "maintenance": maint_labour + material, "operating": op_cost}
    by_machine = {}
    for m in fe["equipment"]:
        by_machine.setdefault(m["equipment_id"], {"equipment_id": m["equipment_id"], "fuel": 0, "operating": 0})["fuel"] = m["litres"] * fin["fuel_price_per_l"]
    for m in eqt["equipment"]:
        d = by_machine.setdefault(m["equipment_id"], {"equipment_id": m["equipment_id"], "fuel": 0, "operating": 0})
        d["operating"] = (m["operating_h"] + m["idle_h"]) * rate.get(m["type"], 0)
    for d in by_machine.values():
        d["total"] = round(d["fuel"] + d["operating"], 2)
        d["fuel"], d["operating"] = round(d["fuel"], 2), round(d["operating"], 2)
    return {
        "currency": fin["currency"], "period_days": round(days, 2), "bases": BASES,
        "assumptions": {"fuel_price_per_l": fin["fuel_price_per_l"], "labour_rate_per_h": fin["labour_rate_per_h"],
                        "margin_per_t": fin["margin_per_t"], "operating_cost_per_h": rate, "budget_per_day": fin["budget_per_day"]},
        "figures": {
            "fuel_litres": _fig(fe["litres"], "calculated", "Derived from falling fuel levels; refuelling ignored."),
            "fuel_cost": _fig(fuel_cost, "calculated", "litres x fuel price"),
            "maintenance_labour_hours": _fig(labour_h, "recorded", f"{len(done)} work orders completed in the period"),
            "maintenance_labour_cost": _fig(maint_labour, "calculated", "recorded hours x labour rate"),
            "maintenance_material_cost": _fig(material, "recorded", "ERP material cost"),
            "operating_cost": _fig(op_cost, "calculated", "operating and idle hours x per-hour rate (excludes fuel and maintenance)"),
            "total_cost": _fig(sum(actual.values()), "calculated", "fuel + maintenance + operating; no deferred production included"),
        },
        "budget": {k: round(v, 2) for k, v in budget.items()},
        "actual": {k: round(v, 2) for k, v in actual.items()},
        "variance": {k: round(actual[k] - budget[k], 2) for k in actual},
        "waterfall": _waterfall(budget, actual),
        "by_machine": sorted(by_machine.values(), key=lambda d: -d["total"]),
        "deferred": deferred_production(ops, start, stop, eqt, fin, now),
        "abnormal_fuel_loss": _fig(fe["abnormal_l"] * fin["fuel_price_per_l"], "calculated",
                                   f"{fe['abnormal_l']} L lost faster than normal burn; included in no cost line above (investigate)"),
    }


def _waterfall(budget, actual):
    steps, running = [{"label": "Budget", "value": round(sum(budget.values()), 2), "kind": "total"}], sum(budget.values())
    for k in ("fuel", "maintenance", "operating"):
        d = actual[k] - budget[k]
        running += d
        steps.append({"label": f"{k.title()} variance", "value": round(d, 2), "kind": "delta", "running": round(running, 2)})
    steps.append({"label": "Actual", "value": round(sum(actual.values()), 2), "kind": "total"})
    return steps


def deferred_production(ops, start, end, eqt, fin, now):
    """Tonnes not hauled because haul trucks were down for unplanned reasons, at each truck's own normal rate.
    The rate is the truck's tonnes per operating hour over the 7 days before the window (so the baseline does not
    include the outage being valued)."""
    base_s = start - 7 * 86400
    prod = A.production(ops, base_s, start)
    base_eq = A.equipment_time(ops, base_s, start, now)
    base_op = {m["equipment_id"]: m["operating_h"] for m in base_eq["equipment"]}
    rows, tonnes = [], 0.0
    for m in eqt["equipment"]:
        if m["type"] != "haul_truck" or m["down_unplanned_h"] <= 0:
            continue
        t = next((x for x in prod["by_truck"] if x["equipment_id"] == m["equipment_id"]), None)
        hrs = base_op.get(m["equipment_id"], 0)
        rate = (t["tonnes"] / hrs) if t and hrs >= MIN_BASELINE_H else None
        if rate is None:
            continue
        d = m["down_unplanned_h"] * rate
        tonnes += d
        rows.append({"equipment_id": m["equipment_id"], "down_h": m["down_unplanned_h"], "t_per_operating_h": round(rate, 1),
                     "deferred_t": round(d, 1)})
    return {"tonnes": _fig(tonnes, "estimated", "Unplanned truck downtime x that truck's tonnes per operating hour over the prior 7 days"),
            "margin_exposure": _fig(tonnes * fin["margin_per_t"], "estimated",
                                    "Exposure only. Deferred tonnes may be recovered later, so this is not confirmed lost revenue."),
            "by_truck": rows}


def scenario(ops, start, end, fuel_price_pct=0.0, idle_reduction_pct=0.0, availability_gain_pts=0.0, now=None):
    """What-if on the same period. One formula, applied consistently:
       new fuel cost  = (litres - idle_litres x idle_reduction) x fuel_price x (1 + price change)
       extra tonnes   = haul truck scheduled hours x availability gain x tonnes per operating hour (fleet average)
       extra margin   = extra tonnes x margin per tonne (margin is contribution after variable costs, so no extra cost is deducted)"""
    for name, v, lo, hi in (("fuel_price_pct", fuel_price_pct, -50, 100), ("idle_reduction_pct", idle_reduction_pct, 0, 100),
                            ("availability_gain_pts", availability_gain_pts, 0, 20)):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"{name} must be a number between {lo} and {hi}")
    now = now if now is not None else ops.clock()
    stop = min(end, now)
    fin = ops.settings()["finance"]
    fe = A.fuel(ops, start, stop)
    eqt = A.equipment_time(ops, start, stop, now)
    prod = A.production(ops, start, stop)
    price = fin["fuel_price_per_l"]
    base_fuel = fe["litres"] * price
    new_fuel = (fe["litres"] - fe["idle_l"] * idle_reduction_pct / 100) * price * (1 + fuel_price_pct / 100)
    trucks = [m for m in eqt["equipment"] if m["type"] == "haul_truck"]
    op_h = sum(m["operating_h"] for m in trucks)
    sched_h = sum(m["operating_h"] + m["idle_h"] + m["down_unplanned_h"] for m in trucks)
    t_per_h = prod["tonnes"] / op_h if op_h else 0
    extra_t = sched_h * availability_gain_pts / 100 * t_per_h
    extra_margin = extra_t * fin["margin_per_t"]
    return {"basis": "hypothetical", "currency": fin["currency"], "inputs": {
                "fuel_price_pct": fuel_price_pct, "idle_reduction_pct": idle_reduction_pct, "availability_gain_pts": availability_gain_pts},
            "baseline": {"fuel_cost": round(base_fuel, 2), "idle_litres": fe["idle_l"], "tonnes": prod["tonnes"],
                         "truck_scheduled_h": round(sched_h, 1), "t_per_operating_h": round(t_per_h, 1)},
            "result": {"fuel_cost": round(new_fuel, 2), "fuel_cost_change": round(new_fuel - base_fuel, 2),
                       "extra_tonnes": round(extra_t, 1), "extra_margin": round(extra_margin, 2),
                       "net_effect": round(extra_margin - (new_fuel - base_fuel), 2)},
            "note": "What-if arithmetic on this period's measured activity. It is not a forecast, and the effects are not "
                    "guaranteed to be additive in practice (for example, fewer idle hours also change availability)."}
