"""Guided demonstration scenarios.

Each scenario runs on its own throw-away Ops + ERP pair (temporary folder, random local ports, simulated clock), so a
demonstration can never read or change the main database and can never reach anything outside this process. Resetting
simply discards the sandbox. Every number in a scenario result is read back from that sandbox, not typed in.
"""
import tempfile
import threading
import time
from datetime import date

from . import analytics as A
from . import dq, finance
from .db import connect, utc_iso
from .erp import Erp
from .ops import Ops
from .sim import Simulator
from .web import erp_handler, start

SCENARIOS = {
    "overheating": ("Equipment overheating", "A haul truck's engine runs hot, the rules engine raises an alert, a work order is created in the ERP, a technician repairs it and the alert clears."),
    "erp_outage": ("ERP outage and recovery", "The ERP goes down while alerts are firing. Work orders queue with exponential backoff, a lost response is retried safely, and nothing is duplicated."),
    "data_quality": ("Data quality failure", "A flaky sensor sends impossible values. Bad readings are rejected and logged, the issue register fills, and an analyst investigates without touching source history."),
    "underperformance": ("Production underperformance", "A truck breaks down mid-shift. Tonnes fall behind target, availability drops and the financial exposure is estimated (never booked as lost revenue)."),
    "handover": ("Shift handover", "The night shift ends with open work orders and an alert. The handover report is produced with production, equipment and open items."),
}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Lab:
    """An isolated Ops + ERP + simulator with a simulated clock."""

    def __init__(self, seed=11):
        self.tmp = tempfile.TemporaryDirectory(prefix="minops-lab-")
        self.clock = Clock(time.time() - 3 * 3600)
        self.erp = Erp(f"{self.tmp.name}/erp.db", "lab-key")
        self.srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.ops = Ops(f"{self.tmp.name}/ops.db", f"http://127.0.0.1:{self.srv.server_port}", "lab-key", clock=self.clock, auto_flush=False)
        self.sim = Simulator(seed)
        self.ops.sim = self.sim
        self.ops.on_work_order_completed = self.sim.clear_faults

    def run(self, seconds, step=30, machines=None, noise=False):
        end = self.clock.t + seconds
        t = self.clock.t
        while t < end:
            t += step
            self.clock.t = t
            for eid in machines or self.sim.machines:
                r = self.sim.reading(eid, t)
                for x in (self.sim.noisy(r, 0.0) if not noise else self.sim.noisy(r, 0.2)):
                    self.ops.ingest(x)
                for cyc in self.sim.drain_cycles(eid):
                    self.ops.ingest_cycle(cyc)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()


def _step(title, text, evidence=None):
    return {"title": title, "text": text, "evidence": evidence or {}}


def _alert(ops, eid, rule):
    return next((a for a in ops.alerts(limit=100) if a["equipment_id"] == eid and a["rule"] == rule), None)


def overheating(lab):
    ops, steps, eid = lab.ops, [], "HT-03"
    lab.run(900, machines=[eid])
    steps.append(_step("Normal running", "HT-03 hauls normally for 15 minutes.",
                       {"temperature_c": ops.history(eid, 5)[-1]["engine_temp_c"], "open_alerts": ops.stats()["open_alerts"]}))
    lab.sim.set_fault(eid, "overheat")
    lab.run(240, machines=[eid])
    a = _alert(ops, eid, "ENGINE_TEMP_HIGH")
    steps.append(_step("Fault injected", "The cooling system fails (simulated). Temperature climbs past the limit and the rule fires.",
                       {"alert": a and {"id": a["id"], "rule": a["rule"], "detail": a["detail"]}}))
    ops.flush_outbox()
    a = _alert(ops, eid, "ENGINE_TEMP_HIGH")
    ob = ops._rows("SELECT * FROM outbox ORDER BY id DESC LIMIT 1")[0]
    steps.append(_step("Work order created in the ERP", "The alert was delivered through the outbox. The correlation id ties every step together.",
                       {"work_order": a["work_order_ref"], "correlation_id": ob["correlation_id"],
                        "timeline": [e["step"] for e in ops.integration_events(ob["correlation_id"])]}))
    f = next(x for x in ops.fleet() if x["id"] == eid)
    steps.append(_step("Protective shutdown", "After sustained over-temperature the machine trips to protect the engine.",
                       {"engine_on": bool(f["engine_on"]), "state": f["state"], "temperature_c": f["engine_temp_c"]}))
    h_before = next(h for h in A.health(ops, lab.clock.t) if h["equipment_id"] == eid)
    ops.acknowledge_work_order(a["work_order_ref"])
    lab.clock.t += 1800
    status, wo = ops.complete_work_order(a["work_order_ref"], 3.0, 640.0)
    lab.run(600, machines=[eid])
    a = _alert(ops, eid, "ENGINE_TEMP_HIGH")
    f = next(x for x in ops.fleet() if x["id"] == eid)
    steps.append(_step("Repaired and recovered", "The work order is completed with labour and material cost. The machine restarts and the alert clears once the temperature falls.",
                       {"work_order_status": wo["status"], "labour_hours": wo["labour_hours"], "alert_closed": bool(a["closed_at"]),
                        "engine_on": bool(f["engine_on"]), "temperature_c": f["engine_temp_c"],
                        "health_before": h_before["score"], "health_after": next(h for h in A.health(ops, lab.clock.t) if h["equipment_id"] == eid)["score"]}))
    return steps


def erp_outage(lab):
    ops, steps = lab.ops, []
    lab.run(300, machines=["HT-01", "HT-02"])
    lab.erp.chaos["down"] = True
    lab.sim.set_fault("HT-01", "overheat")
    lab.run(240, machines=["HT-01", "HT-02"])
    ops.flush_outbox()
    ob = ops._rows("SELECT * FROM outbox ORDER BY id")
    steps.append(_step("ERP goes down", "An alert fires while the ERP is unreachable. The event stays in the outbox and Ops keeps ingesting.",
                       {"erp_status": ops.integration_summary()["erp_status"], "outbox": [(o["status"], o["attempts"]) for o in ob],
                        "readings_still_accepted": ops.stats()["readings"]}))
    delays = []
    for _ in range(3):
        row = ops._rows("SELECT next_attempt_at FROM outbox WHERE status='pending' LIMIT 1")[0]
        lab.clock.t = row["next_attempt_at"] + 0.1
        ops.flush_outbox(respect_backoff=True)
        delays.append(round(ops._rows("SELECT next_attempt_at FROM outbox WHERE status='pending' LIMIT 1")[0]["next_attempt_at"] - lab.clock.t))
    steps.append(_step("Retries back off", "Each failed attempt waits twice as long as the last, up to a cap.", {"retry_delays_s": delays}))
    lab.erp.chaos["down"] = False
    lab.erp.chaos["drop_responses"] = 1
    lab.clock.t += 600
    ops.flush_outbox(respect_backoff=True)
    steps.append(_step("Lost response", "The ERP recovers but its reply to the next request is lost. The ERP did create the work order; Ops cannot know that.",
                       {"erp_work_orders": len(lab.erp.list_work_orders()), "outbox_status": ops._rows("SELECT status FROM outbox")[0]["status"]}))
    lab.erp.chaos["drop_responses"] = 0
    lab.clock.t += 600
    ops.flush_outbox(respect_backoff=True)
    rec = ops.reconcile()
    steps.append(_step("Safe retry, no duplicate", "The retry carries the same idempotency key, so the ERP returns the original work order.",
                       {"erp_work_orders": len(lab.erp.list_work_orders()), "outbox_status": ops._rows("SELECT status FROM outbox")[0]["status"],
                        "reconciled": rec["reconciled"], "matched": rec["matched"]}))
    return steps


def data_quality(lab):
    ops, steps = lab.ops, []
    lab.run(300, machines=["PU-01"])
    base = {"readings": ops.stats()["readings"]}
    bad = [{"engine_temp_c": 999}, {"fuel_pct": -5}, {"engine_on": False, "speed_kph": 20}, {"equipment_id": "HT-99"}, {"ts": "not-a-time"}]
    for i, over in enumerate(bad):
        r = lab.sim.reading("PU-01", lab.clock.t + i + 1)
        r.update(over)
        ops.ingest(r)
    steps.append(_step("Bad data arrives", "A faulty sensor sends five impossible readings. All are rejected at the door; accepted history is untouched.",
                       {"rejected": ops.stats()["rejected"], "accepted_before": base["readings"], "accepted_after": ops.stats()["readings"]}))
    s = dq.summary(ops, lab.clock.t)
    steps.append(_step("Issue register", "Each rejection is classified by rule and grouped per machine and day.",
                       {"issues": [(i["equipment_id"], i["rule"], i["severity"], i["occurrences"]) for i in dq.issues(ops)],
                        "accepted_pct": s["accepted_pct"]}))
    snapshot = ops._rows("SELECT id, reason FROM rejected ORDER BY id")
    issue = dq.issues(ops)[0]
    ev = dq.investigate(ops, issue["id"])
    steps.append(_step("Investigation", "The analyst opens an issue and sees the exact rejected payloads. Source records are read-only.",
                       {"issue": f"{issue['equipment_id']} {issue['rule']}", "evidence_records": len(ev["evidence"])}))
    dq.update(ops, issue["id"], "resolved", "Sensor replaced on next service", "analyst")
    steps.append(_step("Resolution recorded", "Only the register entry changes. The rejected records remain exactly as received.",
                       {"issue_status": dq.investigate(ops, issue["id"])["issue"]["status"],
                        "source_unchanged": ops._rows("SELECT id, reason FROM rejected ORDER BY id") == snapshot}))
    return steps


def underperformance(lab):
    ops, steps = lab.ops, []
    trucks = ["HT-01", "HT-02", "HT-03", "HT-04"]
    lab.run(6 * 3600, step=60, machines=trucks)                    # history the per-truck rates are measured from
    t0 = lab.clock.t
    lab.run(1800, step=60, machines=trucks)
    steps.append(_step("Healthy running", "Four trucks haul normally.",
                       {"tonnes_first_30_min": A.production(ops, t0, lab.clock.t)["tonnes"], "trucks": 4}))
    lab.sim.set_fault("HT-02", "maintenance")
    lab.sim.set_fault("HT-03", "maintenance")
    lab.run(5400, step=60, machines=trucks)
    t1 = lab.clock.t
    early, late = A.production(ops, t0, t0 + 1800)["tonnes"], A.production(ops, t0 + 1800, t1)["tonnes"]
    steps.append(_step("Two trucks stop", "HT-02 and HT-03 stop. Compare tonnes per hour before and after, from completed cycles.",
                       {"t_per_h_before": round(early * 2, 1), "t_per_h_after": round(late / 1.5, 1),
                        "change_pct": round(100 * ((late / 1.5) - early * 2) / (early * 2), 1)}))
    eqt = {m["equipment_id"]: m for m in A.equipment_time(ops, t0, t1)["equipment"]}
    steps.append(_step("Availability falls", "Availability and downtime come from recorded state intervals, not from assumptions.",
                       {m: {"availability_pct": eqt[m]["availability_pct"], "unplanned_down_h": eqt[m]["down_unplanned_h"]} for m in ("HT-02", "HT-03")}))
    c = finance.costs(ops, t0, t1, t1)
    d = c["deferred"]
    steps.append(_step("Exposure, not loss", "Deferred production is estimated from each truck's own earlier rate. It is kept apart from costs and is not confirmed lost revenue.",
                       {"deferred_tonnes": d["tonnes"]["value"], "basis": d["tonnes"]["basis"], "margin_exposure_aud": d["margin_exposure"]["value"],
                        "caveat": d["margin_exposure"]["note"], "total_cost_aud": c["figures"]["total_cost"]["value"]}))
    return steps


def handover(lab):
    ops, steps = lab.ops, []
    lab.run(3600, step=60, machines=["HT-01", "HT-02", "EX-01"])
    lab.sim.set_fault("HT-01", "overheat")
    lab.run(300, step=30, machines=["HT-01", "HT-02", "EX-01"])
    ops.flush_outbox()
    day, which = A.shift_of(lab.clock.t)
    rep = A.shift_report(ops, day, which, lab.clock.t)
    steps.append(_step("Shift so far", "Production, equipment and fuel for the shift in progress.",
                       {"shift": rep["label"], "tonnes": rep["production"]["tonnes"], "availability_pct": rep["equipment"]["availability_pct"],
                        "fuel_l": rep["fuel"]["litres"]}))
    steps.append(_step("Open items", "Alerts raised and work orders still open are carried into the handover.",
                       {"alerts": [(a["equipment_id"], a["rule"]) for a in rep["alerts"]], "open_work_orders": [w["id"] for w in rep["open_at_handover"]]}))
    csv_text = A.shift_report_csv(rep)
    steps.append(_step("Report generated", "The report is available as CSV and as a printable page (save as PDF from the browser).",
                       {"csv_rows": csv_text.count("\n"), "printable_html_bytes": len(A.shift_report_html(rep)), "overnight_window": f"{rep['start_awst']} to {rep['end_awst']} AWST"}))
    return steps


RUNNERS = {"overheating": overheating, "erp_outage": erp_outage, "data_quality": data_quality,
           "underperformance": underperformance, "handover": handover}


def run(name):
    if name not in RUNNERS:
        raise KeyError(name)
    lab, t0 = Lab(), time.time()
    try:
        steps = RUNNERS[name](lab)
        return {"scenario": name, "title": SCENARIOS[name][0], "description": SCENARIOS[name][1], "steps": steps,
                "sandbox": "isolated temporary instance, discarded after this run", "seconds": round(time.time() - t0, 1)}
    finally:
        lab.close()
