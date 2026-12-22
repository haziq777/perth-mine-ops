"""Read-model and workflow routes: overview, analytics, equipment twin, shifts, finance, data quality, security, system.
Registered on top of the core routes in web.py through `extension(api)`."""
import os
import platform
import sqlite3
import sys
import time
from datetime import date

from . import analytics as A
from . import controls, copilot, dq, finance, scenarios
from .db import connect, epoch_of, utc_iso
from .ops import EQUIPMENT, TYPE_LABEL
from .security import ROLES, permission_matrix_markdown
from .web import Reply


def _window(c, default_h=24, max_h=720):
    """(start, end, hours): a trailing window ending now."""
    hours = c.int_arg("hours", default_h, 1, max_h)
    end = c.h.api.ops.clock()
    return end - hours * 3600, end, hours


def _compare(cur, prev):
    return None if prev in (None, 0) or cur is None else round(100 * (cur - prev) / prev, 1)


def extension(api):
    ops, auth, R = api.ops, api.auth, api.route
    ops.start_time = getattr(ops, "start_time", time.time())

    R("GET", "/api/overview", "analytics.view", lambda c: (200, A.overview(ops)))
    R("GET", "/api/kpi-dictionary", "analytics.view", lambda c: (200, {"kpis": A.KPI_DICTIONARY, "not_available": A.NOT_AVAILABLE}))

    def production(c):
        s, e, h = _window(c)
        cur, prev = A.production(ops, s, e), A.production(ops, s - h * 3600, s)
        return 200, {"hours": h, "current": cur, "previous": prev, "tonnes_change_pct": _compare(cur["tonnes"], prev["tonnes"]),
                     "series": A.production_series(ops, s, e, 3600 if h <= 72 else 6 * 3600),
                     "target_t_per_shift": ops.settings()["production"]["target_t_per_shift"]}
    R("GET", "/api/production", "analytics.view", production)

    def performance(c):
        s, e, h = _window(c)
        cur, prev = A.equipment_time(ops, s, e), A.equipment_time(ops, s - h * 3600, s)
        fleet, pfleet = A.fleet_availability(cur), A.fleet_availability(prev)
        return 200, {"hours": h, "fleet": fleet, "previous_fleet": pfleet, **cur}
    R("GET", "/api/equipment-performance", "analytics.view", performance)

    def fuel(c):
        s, e, h = _window(c)
        cur, prev = A.fuel_efficiency(ops, s, e), A.fuel_efficiency(ops, s - h * 3600, s)
        return 200, {"hours": h, "current": cur, "previous": {k: prev[k] for k in ("litres", "l_per_tonne", "idle_share_pct")},
                     "l_per_tonne_change_pct": _compare(cur["l_per_tonne"], prev["l_per_tonne"])}
    R("GET", "/api/fuel", "analytics.view", fuel)

    def maint(c):
        s, e, h = _window(c, 168)
        return 200, {"hours": h, "current": A.maintenance(ops, s, e), "previous": A.maintenance(ops, s - h * 3600, s),
                     "recurring": A.recurring_faults(ops, 7)}
    R("GET", "/api/maintenance", "analytics.view", maint)
    R("GET", "/api/health-scores", "analytics.view", lambda c: (200, {"scores": A.health(ops), "weights": A.HEALTH_WEIGHTS,
        "method": "Rule-based weighted score. No machine learning is used. A missing component is left out and the others are rescaled; "
                  "confidence shows how much of the evidence was available."}))
    R("GET", "/api/anomalies", "analytics.view", lambda c: (200, {"anomalies": A.anomalies(ops)}))

    # ---- digital twin ----
    def equipment(c):
        eid = c.params["id"]
        with connect(ops.path) as cx:
            e = cx.execute("SELECT * FROM equipment WHERE id=?", (eid,)).fetchone()
        if not e:
            return 404, {"error": "unknown equipment", "code": "not_found"}
        now = ops.clock()
        fleet = next((f for f in ops.fleet() if f["id"] == eid), None)
        eqt = next(m for m in A.equipment_time(ops, now - 86400, now)["equipment"] if m["equipment_id"] == eid)
        hs = next(h for h in A.health(ops, now) if h["equipment_id"] == eid)
        wos = [w for w in (ops.work_orders() or []) if w.get("equipment_id") == eid]
        al = ops.alerts(limit=500)
        fe = next((m for m in A.fuel(ops, now - 86400, now)["equipment"] if m["equipment_id"] == eid), None)
        cyc = next((t for t in A.production(ops, now - 86400, now)["by_truck"] if t["equipment_id"] == eid), None)
        with connect(ops.path) as cx:
            trend = [dict(r) for r in cx.execute("SELECT ts, score FROM health_snapshots WHERE equipment_id=? ORDER BY ts DESC LIMIT 100", (eid,))]
        return 200, {"master": {k: e[k] for k in e.keys()}, "type_label": TYPE_LABEL[e["type"]], "live": fleet,
                     "time_24h": eqt, "health": hs, "health_trend": trend[::-1],
                     "work_orders": wos[:50], "alerts": [a for a in al if a["equipment_id"] == eid][:50],
                     "fuel_24h": fe, "production_24h": cyc,
                     "maintenance_history": [w for w in wos if w["status"] == "completed"][:20]}
    R("GET", "/api/equipment/{id}", "ops.view", equipment)

    # ---- shifts ----
    def shift_list(c):
        with connect(ops.path) as db:
            first = db.execute("SELECT MIN(ts) FROM telemetry").fetchone()[0]
        first = epoch_of(first) if first else None
        return {"shifts": [
            {**s, "production": A.production(ops, s["start"], s["end"], ops.clock())["tonnes"],
             "has_data": first is not None and s["end"] > first}          # a shift that ended before the first reading has no data, not zero output
            for s in A.recent_shifts(ops.clock(), c.int_arg("n", 14, 1, 60))],
        "target_t_per_shift": ops.settings()["production"]["target_t_per_shift"]}
    R("GET", "/api/shifts", "analytics.view", lambda c: (200, shift_list(c)))

    def shift(c):
        try:
            day, which = date.fromisoformat(c.params["date"]), c.params["which"]
        except ValueError:
            raise ValueError("date must be YYYY-MM-DD")
        if which not in ("day", "night"):
            raise ValueError("shift must be day or night")
        return A.shift_report(ops, day, which)
    R("GET", "/api/shifts/{date}/{which}", "analytics.view", lambda c: (200, shift(c)))
    R("GET", "/api/shifts/{date}/{which}/report.csv", "export.view", lambda c: Reply(
        200, "text/csv; charset=utf-8", A.shift_report_csv(shift(c)).encode(),
        {"Content-Disposition": f'attachment; filename="handover-{c.params["date"]}-{c.params["which"]}.csv"'}))
    R("GET", "/api/shifts/{date}/{which}/report.html", "export.view", lambda c: Reply(
        200, "text/html; charset=utf-8", A.shift_report_html(shift(c)).encode()))

    # ---- finance ----
    def costs(c):
        s, e, h = _window(c)
        return 200, finance.costs(ops, s, e)
    R("GET", "/api/finance/costs", "finance.view", costs)

    def scenario(c):
        s, e, h = _window(c)
        b = c.body
        return 200, finance.scenario(ops, s, e, b.get("fuel_price_pct", 0), b.get("idle_reduction_pct", 0), b.get("availability_gain_pts", 0))
    R("POST", "/api/finance/scenario", "finance.view", scenario)

    # ---- data quality ----
    R("GET", "/api/dq/summary", "dq.view", lambda c: (200, dq.summary(ops, hours=c.int_arg("hours", 24, 1, 720))))
    R("GET", "/api/dq/issues", "dq.view", lambda c: (200, {"issues": dq.issues(ops, c.arg("status"), c.int_arg("limit", 100, 1, 500),
                                                                           c.int_arg("offset", 0, 0, 10 ** 7))}))
    R("GET", "/api/dq/lineage", "dq.view", lambda c: (200, dq.LINEAGE))

    def dq_one(c):
        r = dq.investigate(ops, int(c.params["id"]))
        return (200, r) if r else (404, {"error": "unknown issue", "code": "not_found"})
    R("GET", "/api/dq/issues/{id}", "dq.view", dq_one)

    def dq_update(c):
        r = dq.update(ops, int(c.params["id"]), c.body.get("status"), c.body.get("notes"), c.principal.username)
        if r is None:
            return 404, {"error": "unknown issue", "code": "not_found"}
        if auth:
            auth.audit(c.principal.username, "dq.update", f"dq_issue:{c.params['id']}", detail={"status": c.body.get("status")},
                       role=c.principal.role, ip=c.ip)
        return 200, {"issue": r}
    R("POST", "/api/dq/issues/{id}", "dq.resolve", dq_update)

    # ---- security centre and system health ----
    R("GET", "/api/security/controls", "security.view", lambda c: (200, {
        "controls": controls.register(), "threats": [dict(zip(("threat", "mitigation", "controls"), t)) for t in controls.THREATS],
        "roles": {k: {"label": v[0], "permissions": sorted(v[1])} for k, v in ROLES.items()},
        "matrix_markdown": permission_matrix_markdown(),
        "disclaimer": "These are the controls built into this demo. It has not been independently audited or certified, "
                      "and nothing here is a claim of compliance with any standard."}))

    def security_events(c):
        if not auth:
            return 200, {"events": []}
        rows = [r for r in auth.audit_rows(500) if r["action"].startswith(("auth.", "authz.", "csrf."))]
        return 200, {"events": rows[:100], "failed_logins_24h": sum(r["action"] == "auth.login" and r["outcome"] != "success" for r in rows),
                     "denials_24h": sum(r["outcome"] == "denied" for r in rows)}
    R("GET", "/api/security/events", "security.view", security_events)

    def system(c):
        with connect(ops.path) as cx:
            tables = {t: cx.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
                      ("telemetry", "haul_cycles", "state_log", "alerts", "outbox", "integration_events", "rejected", "duplicates", "dq_issues")}
        try:
            status, _ = ops._erp("GET", "/health")
            erp = "online" if status == 200 else f"error {status}"
        except OSError:
            erp = "unreachable"
        size = os.path.getsize(ops.path) if os.path.exists(ops.path) else None
        return 200, {"uptime_s": round(time.time() - ops.start_time), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                     "platform": f"{platform.system()} {platform.machine()}", "erp": erp, "simulator_running": bool(ops.sim and ops.sim.live),
                     "database_bytes": size, "tables": tables, "sse_subscribers": ops.subscriber_count(),
                     "retention_days": 30, "assets": len(EQUIPMENT)}
    R("GET", "/api/system", "monitor.view", system)

    # ---- copilot (read-only) ----
    def ask(c):
        q = c.body.get("question")
        if not isinstance(q, str):
            raise ValueError("question must be text")
        res = copilot.ask(ops, c.principal, q)
        if auth:
            auth.audit(c.principal.username, "copilot.ask", f"intent:{res['intent']}", "denied" if res["refused"] else "success",
                       detail={"length": len(q)}, role=c.principal.role, ip=c.ip)
        return 200, res
    R("POST", "/api/copilot", "copilot.use", ask)
    R("GET", "/api/copilot/examples", "copilot.use", lambda c: (200, {"examples": copilot.EXAMPLES}))

    # ---- guided demonstration scenarios: isolated sandboxes, never the live data ----
    demo_cache, demo_lock = {}, __import__("threading").Lock()

    R("GET", "/api/demo", "ops.view", lambda c: (200, {"scenarios": [
        {"id": k, "title": v[0], "description": v[1], "result": demo_cache.get(k)} for k, v in scenarios.SCENARIOS.items()],
        "note": "Each scenario runs in a separate temporary instance and cannot change live data."}))

    def demo_run(c):
        name = c.params["name"]
        if name not in scenarios.RUNNERS:
            return 404, {"error": "unknown scenario", "code": "not_found"}
        with demo_lock:
            res = scenarios.run(name)
            demo_cache[name] = res
        if auth:
            auth.audit(c.principal.username, "demo.run", f"scenario:{name}", role=c.principal.role, ip=c.ip)
        return 200, res
    R("POST", "/api/demo/{name}/run", "simulation.run", demo_run)

    def demo_reset(c):
        demo_cache.clear()
        if auth:
            auth.audit(c.principal.username, "demo.reset", "scenarios", role=c.principal.role, ip=c.ip)
        return 200, {"reset": True}
    R("POST", "/api/demo/reset", "simulation.run", demo_reset)
