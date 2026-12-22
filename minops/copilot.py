"""Mine Ops Copilot: a read-only, deterministic assistant.

It does not use a language model and it does not generate SQL. A question is matched to one of a fixed set of intents; each
intent calls an existing, permission-checked analytics function and formats the result. Every answer separates facts (read
from records, each with its source) from estimates, cites the records it used, and states when the data cannot show a cause.
Requests to operate equipment or change data are refused. An external language model could be added behind the same
interface, but would only ever be handed the structured result of these functions, never database access.
"""
import re
from datetime import timedelta

from . import analytics as A
from . import dq, finance

EID = re.compile(r"\b(HT|EX|LD|PU|WT|DZ)[- ]?(\d{2})\b", re.I)
COMMANDS = re.compile(r"\b(stop|start|restart|shut ?down|turn (off|on)|reboot|reset|delete|remove|drop|update|change|set|inject|"
                      r"override|disable|enable|create|approve|close the alert|complete the work order)\b", re.I)
SQLISH = re.compile(r"\b(select|insert|drop table|union|--|;)\b", re.I)

EXAMPLES = ["Which machines are at risk?", "How much did we move this shift?", "What is the availability of HT-04?",
            "Which work orders are overdue?", "How is fuel efficiency?", "Is the ERP integration healthy?",
            "How is data quality?", "Why did HT-04 raise an alert?", "What are the costs today?", "Give me a handover summary"]


def _eid(q):
    m = EID.search(q)
    return f"{m.group(1).upper()}-{m.group(2)}" if m else None


def _hours(q, default=24):
    ql = q.lower()
    if re.search(r"\b(week|7 days)\b", ql):
        return 168
    if re.search(r"\b(3 days|72 h)", ql):
        return 72
    if re.search(r"\b(hour)\b", ql) and not re.search(r"\b24\b", ql):
        return 1
    return default


class Answer:
    def __init__(self, intent):
        self.intent, self.text, self.facts, self.estimates, self.cites, self.notes, self.refused = intent, "", [], [], [], [], False

    def fact(self, label, value, source):
        self.facts.append({"label": label, "value": value, "source": source})

    def dump(self):
        return {"intent": self.intent, "answer": self.text, "facts": self.facts, "estimates": self.estimates,
                "citations": self.cites, "notes": self.notes, "refused": self.refused, "read_only": True}


def ask(ops, principal, question):
    q = (question or "").strip()[:300]
    if not q:
        return _help("empty")
    if COMMANDS.search(q) or SQLISH.search(q):
        a = Answer("refused")
        a.refused = True
        a.text = ("I am read-only. I can't operate equipment, change records or run queries you write. "
                  "Use the Work Orders page or the simulation controls for actions your role allows.")
        a.notes = ["Examples I can answer: " + "; ".join(EXAMPLES[:4])]
        return a.dump()
    ql, now, eid = q.lower(), ops.clock(), _eid(q)

    def need(perm):
        if principal.can(perm):
            return None
        a = Answer("denied")
        a.refused = True
        a.text = "Your role does not have access to that information."
        a.notes = [f"Required permission: {perm}"]
        return a.dump()

    if re.search(r"handover|hand over|shift (summary|report)", ql):
        return need("analytics.view") or _handover(ops, now)
    if re.search(r"\b(why|cause|reason|explain)\b", ql) and eid:
        return need("ops.view") or _why(ops, eid, now)
    if re.search(r"\berp\b|integration|outbox|dead.?letter|\bsync", ql):
        return need("integration.view") or _integration(ops)
    if re.search(r"health|at risk|risk|worst|lowest|condition", ql):
        return need("analytics.view") or _health(ops, eid, now)
    if re.search(r"available|availability|downtime|uptime|mtbf|mttr|utilis", ql):
        return need("analytics.view") or _availability(ops, eid, _hours(ql), now)
    if re.search(r"tonne|production|mov(e|ed)\\b|haul|cycle|payload|target", ql):
        return need("analytics.view") or _production(ops, now)
    if re.search(r"fuel|diesel|idle fuel|litre", ql):
        return need("analytics.view") or _fuel(ops, _hours(ql), now)
    if re.search(r"work order|overdue|backlog|maintenance", ql):
        return need("ops.view") or _work_orders(ops, now)
    if re.search(r"data quality|rejected|bad data|dq\b|sensor", ql):
        return need("dq.view") or _dq(ops, now)
    if re.search(r"cost|financ|budget|dollar|aud|revenue|exposure|spend", ql):
        return need("finance.view") or _finance(ops, _hours(ql), now)
    if re.search(r"alert", ql):
        return need("ops.view") or _alerts(ops, eid)
    return _help("unmatched")


def _help(why):
    a = Answer("help")
    a.text = "I couldn't match that to something I can look up." if why == "unmatched" else "Ask me a question about the operation."
    a.notes = ["Try: " + "; ".join(EXAMPLES)]
    return a.dump()


def _health(ops, eid, now):
    a = Answer("health")
    scores = sorted(A.health(ops, now), key=lambda h: (h["score"] is None, h["score"]))
    if eid:
        scores = [h for h in scores if h["equipment_id"] == eid]
        if not scores:
            a.text = f"I don't know equipment {eid}."
            return a.dump()
    low = scores[:3]
    a.text = "Lowest health scores right now: " + ", ".join(f"{h['equipment_id']} {h['score']} ({h['band']})" for h in low) + "."
    for h in low:
        worst = min(h["components"], key=lambda c: c["score"])
        a.fact(f"{h['equipment_id']} health score", h["score"], "analytics.health (rule-based)")
        a.fact(f"{h['equipment_id']} weakest component", f"{worst['name']} {worst['score']} ({worst['evidence']})", "analytics.health")
        a.cites.append({"type": "equipment", "id": h["equipment_id"]})
    a.notes = ["The score is a transparent weighted rule, not a prediction. It does not establish why a machine scores low."]
    return a.dump()


def _production(ops, now):
    a = Answer("production")
    day, which = A.shift_of(now)
    r = A.shift_report(ops, day, which, now)
    p = r["production"]
    a.text = (f"{p['tonnes']:,.0f} t moved so far this shift ({r['label']}), {p['cycles']} cycles, "
              f"{p['attainment_pct']}% of the {p['target_t']:,} t shift target with {r['elapsed_pct']}% of the shift elapsed.")
    a.fact("Tonnes this shift", p["tonnes"], "haul_cycles.payload_t")
    a.fact("Cycles", p["cycles"], "haul_cycles")
    a.fact("Previous same shift", p["previous_tonnes"], "haul_cycles")
    for t in p["by_truck"][:5]:
        a.cites.append({"type": "equipment", "id": t["equipment_id"]})
    a.notes = ["A shift in progress is compared with a full target, so attainment will rise as the shift continues."]
    return a.dump()


def _availability(ops, eid, hours, now):
    a = Answer("availability")
    e = A.equipment_time(ops, now - hours * 3600, now, now)
    if eid:
        m = next((x for x in e["equipment"] if x["equipment_id"] == eid), None)
        if not m:
            a.text = f"I don't know equipment {eid}."
            return a.dump()
        a.text = (f"{eid} over the last {hours} h: availability {m['availability_pct']}%, utilisation {m['utilisation_pct']}%, "
                  f"unplanned downtime {m['down_unplanned_h']} h, planned {m['down_planned_h']} h, {m['stoppages']} stoppage(s).")
        for k in ("availability_pct", "utilisation_pct", "down_unplanned_h", "down_planned_h", "stoppages"):
            a.fact(k, m[k], "state_log + ERP planned work orders")
        a.cites.append({"type": "equipment", "id": eid})
        for i in m["incidents"][:3]:
            a.cites.append({"type": "downtime", "id": f"{eid} {i['start']}"})
    else:
        f = A.fleet_availability(e)
        a.text = (f"Fleet over the last {hours} h: availability {f['availability_pct']}%, utilisation {f['utilisation_pct']}%, "
                  f"{f['unplanned_downtime_h']} h unplanned downtime across {f['stoppages']} stoppage(s).")
        for k, v in f.items():
            a.fact(k, v, "state_log")
    if not e["planned_data_available"]:
        a.notes.append("The ERP could not be reached, so planned maintenance could not be separated from unplanned downtime.")
    return a.dump()


def _fuel(ops, hours, now):
    a = Answer("fuel")
    f = A.fuel_efficiency(ops, now - hours * 3600, now)
    a.text = (f"Last {hours} h: {f['litres']:,.0f} L used (derived from fuel levels), haul trucks {f['l_per_tonne']} L per tonne, "
              f"idle share {f['idle_share_pct']}%.")
    a.fact("Litres", f["litres"], "telemetry.fuel_pct x equipment.tank_l")
    a.fact("Litres per tonne (haul trucks)", f["l_per_tonne"], "fuel / haul_cycles")
    if f["abnormal_l"]:
        a.fact("Abnormal loss", f"{f['abnormal_l']} L", "fuel falling faster than 25% of tank per hour")
        a.notes.append("Abnormal loss is a fast drop in the fuel level. The data cannot say whether it is a leak, theft or a sensor fault.")
    return a.dump()


def _work_orders(ops, now):
    a = Answer("work_orders")
    m = A.maintenance(ops, now - 7 * 86400, now, now)
    if not m["available"]:
        a.text = "The ERP could not be reached, so I can't read work orders."
        return a.dump()
    a.text = f"{m['open']} work orders are open and {m['overdue']} are overdue ({', '.join(m['overdue_ids']) or 'none'})."
    a.fact("Open", m["open"], "ERP work_orders")
    a.fact("Overdue", m["overdue"], "ERP work_orders (due_at < now)")
    a.fact("Average resolution (corrective, 7 days)", f"{m['avg_resolution_h']} h", "ERP work_orders")
    for w in m["overdue_ids"]:
        a.cites.append({"type": "work_order", "id": w})
    return a.dump()


def _integration(ops):
    a = Answer("integration")
    s = ops.integration_summary()
    r = ops.reconcile()
    a.text = (f"ERP is {s['erp_status']}. {s['sent']} events delivered, {s['pending']} pending, {s['dead']} dead-lettered; "
              f"success rate {s['success_rate_pct']}%. Reconciliation: {'clean' if r and r['reconciled'] else 'differences found' if r else 'not possible (ERP unreachable)'}.")
    for k in ("sent", "pending", "dead", "retries"):
        a.fact(k, s[k], "outbox")
    return a.dump()


def _dq(ops, now):
    a = Answer("data_quality")
    s = dq.summary(ops, now)
    a.text = (f"Last 24 h: {s['accepted_pct']}% of received readings accepted ({s['rejected']} rejected, {s['duplicates']} duplicates); "
              f"completeness {s['completeness_pct']}%. Open issues: {s['issues_by_status'].get('open', 0)}.")
    a.fact("Accepted %", s["accepted_pct"], "telemetry / rejected / duplicates")
    a.fact("Completeness %", s["completeness_pct"], "ten-minute slot coverage")
    for i in dq.issues(ops, "open", 5):
        a.cites.append({"type": "dq_issue", "id": i["id"]})
    return a.dump()


def _finance(ops, hours, now):
    a = Answer("finance")
    c = finance.costs(ops, now - hours * 3600, now, now)
    f = c["figures"]
    a.text = (f"Last {hours} h: calculated cost A${f['total_cost']['value']:,.0f} (fuel {f['fuel_cost']['value']:,.0f}, maintenance "
              f"{f['maintenance_labour_cost']['value'] + f['maintenance_material_cost']['value']:,.0f}, operating {f['operating_cost']['value']:,.0f}).")
    for k in ("fuel_cost", "maintenance_material_cost", "maintenance_labour_cost", "operating_cost"):
        a.fact(k, f[k]["value"], f"{f[k]['basis']}: {f[k]['note']}")
    d = c["deferred"]
    a.estimates.append({"label": "Deferred production", "value": d["tonnes"]["value"], "unit": "t", "basis": "estimated"})
    a.estimates.append({"label": "Margin exposure", "value": d["margin_exposure"]["value"], "unit": "AUD", "basis": "estimated"})
    a.notes = ["Costs use synthetic price assumptions. Deferred production is an exposure estimate, not confirmed lost revenue."]
    return a.dump()


def _alerts(ops, eid):
    a = Answer("alerts")
    al = [x for x in ops.alerts(limit=30) if not eid or x["equipment_id"] == eid][:5]
    a.text = "Recent alerts: " + ("; ".join(f"#{x['id']} {x['equipment_id']} {x['rule']} ({'open' if not x['closed_at'] else 'closed'})" for x in al) or "none") + "."
    for x in al:
        a.cites.append({"type": "alert", "id": x["id"]})
        a.fact(f"Alert #{x['id']}", x["detail"], "alerts")
    return a.dump()


def _why(ops, eid, now):
    a = Answer("why")
    al = [x for x in ops.alerts(limit=200) if x["equipment_id"] == eid][:3]
    if not al:
        a.text = f"{eid} has no alerts on record."
        return a.dump()
    top = al[0]
    rows = ops.history(eid, 60, 200)
    a.text = f"The most recent alert for {eid} is #{top['id']} {top['rule']}: {top['detail']} (opened {top['opened_at']})."
    a.fact("Alert detail", top["detail"], "alerts")
    if rows:
        a.fact("Temperature range, last hour", f"{min(r['engine_temp_c'] for r in rows):.0f} to {max(r['engine_temp_c'] for r in rows):.0f} C", "telemetry")
    a.fact("Alerts in the last 3 days for this machine", len(al), "alerts")
    if top["work_order_ref"]:
        a.cites.append({"type": "work_order", "id": top["work_order_ref"]})
    for x in al:
        a.cites.append({"type": "alert", "id": x["id"]})
    a.notes = ["This shows what was recorded when the rule fired. The data does not establish the physical cause; a technician's finding on the work order would."]
    return a.dump()


def _handover(ops, now):
    a = Answer("handover")
    day, which = A.shift_of(now)
    r = A.shift_report(ops, day, which, now)
    p, e = r["production"], r["equipment"]
    a.text = (f"{r['label']} ({r['start_awst']} to {r['end_awst']} AWST): {p['tonnes']:,.0f} t, availability {e['availability_pct']}%, "
              f"{len(r['alerts'])} alert(s), {len(r['open_at_handover'])} open work order(s).")
    a.fact("Tonnes", p["tonnes"], "haul_cycles")
    a.fact("Availability %", e["availability_pct"], "state_log")
    for w in r["open_at_handover"][:5]:
        a.cites.append({"type": "work_order", "id": w["id"]})
    a.notes = ["Open the Shift Performance page for the printable report."]
    return a.dump()
