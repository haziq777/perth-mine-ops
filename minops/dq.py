"""Data quality centre: metrics, the issue register and an investigation workflow.

Investigation never touches source history. The `rejected`, `duplicates` and `telemetry` tables are read-only here;
only the status and notes of a register entry (`dq_issues`) can change, and each change is audited by the caller.
"""
from .db import connect, utc_iso

STATUSES = ("open", "investigating", "resolved")

RULE_HELP = {
    "VALUE_OUT_OF_RANGE": "A reading was outside the physically possible range for its field.",
    "UNKNOWN_EQUIPMENT": "A reading named a machine that is not in the equipment register.",
    "INVALID_TIMESTAMP": "A reading carried a missing, malformed, future or too-old timestamp.",
    "INCONSISTENT_READING": "Fields contradicted each other (for example moving with the engine off, or engine hours going backwards).",
    "CONFLICTING_DUPLICATE": "Two different readings claimed the same machine and timestamp.",
    "ERP_MAPPING_FAILED": "A machine could not be mapped to an ERP asset number.",
    "MISSING_OR_INVALID_FIELD": "A required field was missing or of the wrong type.",
}

LINEAGE = {
    "nodes": [
        {"id": "device", "label": "Equipment telemetry (simulated)", "kind": "source"},
        {"id": "fms", "label": "Fleet management cycles (simulated)", "kind": "source"},
        {"id": "api", "label": "Ops API validation", "kind": "process"},
        {"id": "telemetry", "label": "telemetry", "kind": "store"}, {"id": "cycles", "label": "haul_cycles", "kind": "store"},
        {"id": "rejected", "label": "rejected / duplicates", "kind": "store"}, {"id": "state", "label": "state_log", "kind": "store"},
        {"id": "dq", "label": "dq_issues register", "kind": "store"}, {"id": "rules", "label": "Rules engine", "kind": "process"},
        {"id": "alerts", "label": "alerts", "kind": "store"}, {"id": "outbox", "label": "outbox", "kind": "store"},
        {"id": "erp", "label": "ERP work orders (simulated)", "kind": "source"}, {"id": "export", "label": "Power BI star schema", "kind": "output"},
        {"id": "kpi", "label": "KPI and finance calculations", "kind": "process"},
    ],
    "edges": [["device", "api"], ["fms", "api"], ["api", "telemetry"], ["api", "cycles"], ["api", "rejected"], ["rejected", "dq"],
              ["telemetry", "state"], ["telemetry", "rules"], ["rules", "alerts"], ["alerts", "outbox"], ["outbox", "erp"],
              ["state", "kpi"], ["cycles", "kpi"], ["telemetry", "kpi"], ["erp", "kpi"], ["telemetry", "export"],
              ["alerts", "export"], ["erp", "export"], ["cycles", "export"], ["state", "export"], ["kpi", "export"]],
}


def _rows(ops, sql, args=()):
    with connect(ops.path) as c:
        return [dict(r) for r in c.execute(sql, args)]


def summary(ops, now=None, hours=24):
    now = now if now is not None else ops.clock()
    since = utc_iso(now - hours * 3600)
    n = lambda sql, a=(): _rows(ops, sql, a)[0]["n"]
    ok = n("SELECT COUNT(*) n FROM telemetry WHERE received_at >= ?", (since,))
    rej = n("SELECT COUNT(*) n FROM rejected WHERE received_at >= ?", (since,))
    dup = n("SELECT COUNT(*) n FROM duplicates WHERE received_at >= ?", (since,))
    total = ok + rej + dup
    slots = hours * 6                                           # ten-minute slots in the window
    comp = _rows(ops, "SELECT equipment_id, COUNT(DISTINCT substr(ts, 1, 15)) n FROM telemetry WHERE ts >= ? GROUP BY equipment_id", (since,))
    by_rule = _rows(ops, "SELECT rule, severity, SUM(occurrences) occurrences, COUNT(*) issues FROM dq_issues WHERE day >= ? GROUP BY rule, severity",
                    (since[:10],))
    return {
        "window_hours": hours, "received": total, "accepted": ok, "rejected": rej, "duplicates": dup,
        "accepted_pct": round(100 * ok / total, 2) if total else None,
        "completeness_pct": round(100 * sum(min(slots, r["n"]) for r in comp) / (slots * max(1, len(comp))), 1) if comp else None,
        "completeness_by_equipment": [{"equipment_id": r["equipment_id"], "pct": round(100 * min(1, r["n"] / slots), 1)} for r in comp],
        "issues_by_status": {r["status"]: r["n"] for r in _rows(ops, "SELECT status, COUNT(*) n FROM dq_issues GROUP BY status")},
        "by_rule": [{**r, "help": RULE_HELP.get(r["rule"], "")} for r in by_rule],
        "late_stored_without_state_change": n("SELECT COUNT(*) n FROM telemetry WHERE received_at > ts AND julianday(received_at) - julianday(ts) > 0.0035 AND received_at >= ?", (since,)),
        "definitions": {
            "accepted_pct": "Accepted readings / (accepted + rejected + duplicates) over the window.",
            "completeness_pct": "Average share of ten-minute slots that contain at least one reading, per machine.",
        },
    }


def issues(ops, status=None, limit=100, offset=0):
    sql, args = "SELECT * FROM dq_issues", []
    if status:
        if status not in STATUSES:
            raise ValueError("status must be open, investigating or resolved")
        sql += " WHERE status=?"
        args.append(status)
    return _rows(ops, sql + " ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'investigating' THEN 1 ELSE 2 END, last_seen_at DESC LIMIT ? OFFSET ?",
                 (*args, limit, offset))


def investigate(ops, issue_id):
    """Read-only view of the evidence behind an issue: the rejected records of that machine and day."""
    iss = _rows(ops, "SELECT * FROM dq_issues WHERE id=?", (issue_id,))
    if not iss:
        return None
    i = iss[0]
    ev = _rows(ops, "SELECT id, received_at, reason, payload FROM rejected WHERE COALESCE(equipment_id, 'UNKNOWN')=? AND substr(received_at,1,10)=?"
                    " ORDER BY id DESC LIMIT 20", (i["equipment_id"], i["day"]))
    return {"issue": i, "rule_help": RULE_HELP.get(i["rule"], ""), "evidence": ev,
            "note": "Source records are read-only. Resolving an issue records your notes in the register; it does not edit or delete any reading."}


def update(ops, issue_id, status, notes, actor):
    if status not in STATUSES:
        raise ValueError("status must be open, investigating or resolved")
    notes = (notes or "")[:1000]
    now = utc_iso(ops.clock())
    with ops._lock, connect(ops.path) as c:
        n = c.execute("UPDATE dq_issues SET status=?, notes=?, resolved_at=?, resolved_by=? WHERE id=?",
                      (status, notes, now if status == "resolved" else None, actor if status == "resolved" else None, issue_id)).rowcount
    if not n:
        return None
    return investigate(ops, issue_id)["issue"]
