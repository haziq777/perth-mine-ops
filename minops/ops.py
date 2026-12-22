"""Telemetry ingestion, rules engine and ERP integration layer.

ingest() is one SQLite transaction:  validate -> duplicate check -> store reading -> evaluate rules
-> open/close alerts -> queue work orders in an outbox.  A separate flush step delivers the outbox to
the ERP over HTTP, so a slow or offline ERP never loses a work order and never blocks ingestion.
"""
import json
import math
import queue
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import config
from .db import OPS_SCHEMA, connect, utc_iso

# name, type, erp asset, temp limit C, low-fuel %
EQUIPMENT = [
    ("HT-01", "Haul truck 01", "haul_truck", "AST-10001", 105, 15),
    ("HT-02", "Haul truck 02", "haul_truck", "AST-10002", 105, 15),
    ("HT-03", "Haul truck 03", "haul_truck", "AST-10003", 105, 15),
    ("HT-04", "Haul truck 04", "haul_truck", "AST-10004", 105, 15),
    ("HT-05", "Haul truck 05", "haul_truck", "AST-10005", 105, 15),
    ("PU-01", "Dewatering pump 01", "pump", "AST-10006", 90, 20),
    ("PU-02", "Dewatering pump 02", "pump", "AST-10007", 90, 20),
    ("LD-01", "Wheel loader 01", "loader", "AST-10008", 100, 15),
]
SITE = "Demo site near Boddington, WA (synthetic data)"

RULES = {
    "ENGINE_TEMP_HIGH": dict(severity="critical", work_order=True, priority="high",
                             title="Inspect engine cooling system",
                             description="Engine temperature above the equipment limit"),
    "LOW_FUEL": dict(severity="warning", work_order=True, priority="medium",
                     title="Refuel equipment",
                     description="Fuel level below the low-fuel threshold"),
    "EXCESS_IDLE": dict(severity="info", work_order=False, priority="low",
                        title="Review idle time",
                        description="Engine running without moving for longer than the idle limit"),
}
IDLE_TYPES = ("haul_truck", "loader")   # pumps are meant to run in place

LIMITS = {  # field: (min, max)
    "engine_temp_c": (-40, 150), "fuel_pct": (0, 100), "engine_hours": (0, 200000),
    "lat": (-45, -9), "lon": (112, 154), "speed_kph": (0, 120),
}


def parse_ts(value):
    if not isinstance(value, str):
        raise ValueError
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("timezone required")
    return d.astimezone(timezone.utc)


def validate(p, now):
    """Returns (clean_reading, None) or (None, reason)."""
    if not isinstance(p, dict):
        return None, "body must be a JSON object"
    eid = p.get("equipment_id")
    if not isinstance(eid, str) or not eid.strip():
        return None, "equipment_id is required"
    try:
        ts = parse_ts(p.get("ts"))
    except (ValueError, TypeError):
        return None, "ts must be an ISO-8601 timestamp with a timezone"
    if ts.timestamp() > now + config.MAX_FUTURE_S:
        return None, "ts is in the future"
    if ts.timestamp() < now - config.MAX_AGE_DAYS * 86400:
        return None, f"ts is older than {config.MAX_AGE_DAYS} days"
    clean = {"equipment_id": eid.strip(), "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for field, (lo, hi) in LIMITS.items():
        v = p.get(field)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None, f"{field} must be a number"
        if not lo <= v <= hi:
            return None, f"{field} out of range ({lo} to {hi})"
        clean[field] = float(v)
    if not isinstance(p.get("engine_on"), bool):
        return None, "engine_on must be true or false"
    clean["engine_on"] = p["engine_on"]
    if clean["speed_kph"] > 0 and not clean["engine_on"]:
        return None, "speed above 0 with the engine off"
    return clean, None


class Ops:
    def __init__(self, db_path, erp_url, erp_key=config.ERP_API_KEY, clock=time.time, auto_flush=True):
        self.path, self.erp_url, self.erp_key = db_path, erp_url.rstrip("/"), erp_key
        self.clock, self.auto_flush = clock, auto_flush
        self.sim = None                 # set by app.py so the dashboard can trigger demo faults
        self.on_work_order_completed = None
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._subs, self._subs_lock = set(), threading.Lock()
        with connect(db_path) as c:
            c.executescript(OPS_SCHEMA)
            c.executemany(
                "INSERT OR IGNORE INTO equipment VALUES (?,?,?,?,?,?,?)",
                [(i, n, t, SITE, a, tl, fl) for i, n, t, a, tl, fl in EQUIPMENT])

    # ---- live events -------------------------------------------------------
    def subscribe(self):
        q = queue.Queue()
        with self._subs_lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q):
        with self._subs_lock:
            self._subs.discard(q)

    def publish(self, event):
        event = dict(event, at=self.clock())
        with self._subs_lock:
            for q in list(self._subs):
                q.put(event)

    # ---- ingestion -----------------------------------------------------------
    def _reject(self, c, equipment_id, reason, payload):
        c.execute("INSERT INTO rejected(received_at, equipment_id, reason, payload) VALUES (?,?,?,?)",
                  (utc_iso(self.clock()), equipment_id, reason, json.dumps(payload, default=str)[:2000]))
        self.publish({"type": "rejected", "equipment_id": equipment_id, "reason": reason})

    def ingest(self, payload):
        """Returns (http_status, body).
        201 accepted | 200 duplicate (ignored) | 400 invalid | 404 unknown equipment | 409 conflicting duplicate"""
        clean, err = validate(payload, self.clock())
        if err:
            eid = payload.get("equipment_id") if isinstance(payload, dict) and isinstance(payload.get("equipment_id"), str) else None
            with self._lock, connect(self.path) as c:
                self._reject(c, eid, err, payload)
            return 400, {"status": "rejected", "error": err}

        events, outbox_created = [], False
        with self._lock, connect(self.path) as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                eq = c.execute("SELECT * FROM equipment WHERE id=?", (clean["equipment_id"],)).fetchone()
                if not eq:
                    self._reject(c, clean["equipment_id"], "unknown equipment", payload)
                    c.execute("COMMIT")
                    return 404, {"status": "rejected", "error": "unknown equipment"}

                dup = c.execute("SELECT * FROM telemetry WHERE equipment_id=? AND ts=?",
                                (clean["equipment_id"], clean["ts"])).fetchone()
                if dup:
                    same = all(abs(dup[f] - clean[f]) < 1e-9 for f in LIMITS) and bool(dup["engine_on"]) == clean["engine_on"]
                    if same:
                        c.execute("INSERT INTO duplicates(received_at, equipment_id, ts) VALUES (?,?,?)",
                                  (utc_iso(self.clock()), clean["equipment_id"], clean["ts"]))
                        c.execute("COMMIT")
                        return 200, {"status": "duplicate", "telemetry_id": dup["id"]}
                    reason = "a different reading already exists for this equipment and timestamp"
                    self._reject(c, clean["equipment_id"], reason, payload)
                    c.execute("COMMIT")
                    return 409, {"status": "rejected", "error": reason}

                # engine hours are a running total: they can never go backwards
                prev = c.execute("SELECT engine_hours FROM telemetry WHERE equipment_id=? AND ts<? ORDER BY ts DESC LIMIT 1",
                                 (clean["equipment_id"], clean["ts"])).fetchone()
                nxt = c.execute("SELECT engine_hours FROM telemetry WHERE equipment_id=? AND ts>? ORDER BY ts LIMIT 1",
                                (clean["equipment_id"], clean["ts"])).fetchone()
                if (prev and clean["engine_hours"] < prev["engine_hours"] - 0.01) or \
                   (nxt and clean["engine_hours"] > nxt["engine_hours"] + 0.01):
                    reason = "engine_hours is inconsistent with neighbouring readings (cannot go backwards)"
                    self._reject(c, clean["equipment_id"], reason, payload)
                    c.execute("COMMIT")
                    return 400, {"status": "rejected", "error": reason}

                cur = c.execute(
                    "INSERT INTO telemetry(equipment_id, ts, engine_temp_c, fuel_pct, engine_hours, lat, lon,"
                    " speed_kph, engine_on, received_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (clean["equipment_id"], clean["ts"], clean["engine_temp_c"], clean["fuel_pct"],
                     clean["engine_hours"], clean["lat"], clean["lon"], clean["speed_kph"],
                     int(clean["engine_on"]), utc_iso(self.clock())))
                tid = cur.lastrowid
                events, outbox_created = self._evaluate(c, eq, clean, tid)
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise

        self.publish({"type": "reading", "equipment_id": clean["equipment_id"]})
        for ev in events:
            self.publish(ev)
        if outbox_created and self.auto_flush:
            threading.Thread(target=self.flush_outbox, daemon=True).start()
        return 201, {"status": "accepted", "telemetry_id": tid,
                     "alerts_opened": [e["rule"] for e in events if e["type"] == "alert_opened"],
                     "alerts_closed": [e["rule"] for e in events if e["type"] == "alert_closed"]}

    # ---- rules -------------------------------------------------------------------
    def _evaluate(self, c, eq, r, tid):
        """Run the rules for one stored reading. Returns (events, outbox_created)."""
        newer = c.execute("SELECT 1 FROM telemetry WHERE equipment_id=? AND ts>? LIMIT 1",
                          (eq["id"], r["ts"])).fetchone()
        if newer:        # late/out-of-order reading: keep the data, don't re-judge current state
            return [], False
        events, made_outbox = [], False

        def is_open(rule):
            return c.execute("SELECT 1 FROM alerts WHERE equipment_id=? AND rule=? AND closed_at IS NULL",
                             (eq["id"], rule)).fetchone() is not None

        def open_(rule, detail):
            nonlocal made_outbox
            spec = RULES[rule]
            cur = c.execute("INSERT INTO alerts(equipment_id, rule, severity, detail, opened_at, telemetry_id)"
                            " VALUES (?,?,?,?,?,?)", (eq["id"], rule, spec["severity"], detail, r["ts"], tid))
            if spec["work_order"]:
                c.execute("INSERT INTO outbox(alert_id) VALUES (?)", (cur.lastrowid,))
                made_outbox = True
            events.append({"type": "alert_opened", "alert_id": cur.lastrowid, "equipment_id": eq["id"],
                           "rule": rule, "severity": spec["severity"], "detail": detail})

        def close_(rule):
            row = c.execute("SELECT id FROM alerts WHERE equipment_id=? AND rule=? AND closed_at IS NULL",
                            (eq["id"], rule)).fetchone()
            if row:
                c.execute("UPDATE alerts SET closed_at=? WHERE id=?", (r["ts"], row["id"]))
                events.append({"type": "alert_closed", "alert_id": row["id"], "equipment_id": eq["id"], "rule": rule})

        # engine temperature (with hysteresis so it doesn't flap around the limit)
        if r["engine_temp_c"] > eq["temp_limit_c"]:
            if not is_open("ENGINE_TEMP_HIGH"):
                open_("ENGINE_TEMP_HIGH", f"Engine {r['engine_temp_c']:.0f} C, limit {eq['temp_limit_c']:.0f} C")
        elif r["engine_temp_c"] <= eq["temp_limit_c"] - config.TEMP_HYSTERESIS_C:
            close_("ENGINE_TEMP_HIGH")

        # fuel
        if r["fuel_pct"] < eq["fuel_low_pct"]:
            if not is_open("LOW_FUEL"):
                open_("LOW_FUEL", f"Fuel {r['fuel_pct']:.0f}%, threshold {eq['fuel_low_pct']:.0f}%")
        elif r["fuel_pct"] >= eq["fuel_low_pct"] + config.FUEL_RECOVER_MARGIN_PCT:
            close_("LOW_FUEL")

        # idle: engine on and not moving, continuously for IDLE_MINUTES
        if eq["type"] in IDLE_TYPES:
            idle_now = r["engine_on"] and r["speed_kph"] == 0
            if not idle_now:
                close_("EXCESS_IDLE")
            elif not is_open("EXCESS_IDLE"):
                rows = c.execute("SELECT ts, engine_on, speed_kph FROM telemetry WHERE equipment_id=? AND ts<=?"
                                 " ORDER BY ts DESC LIMIT 400", (eq["id"], r["ts"])).fetchall()
                start = r["ts"]
                for row in rows:
                    if not (row["engine_on"] and row["speed_kph"] == 0):
                        break
                    start = row["ts"]
                minutes = (parse_ts(r["ts"]) - parse_ts(start)).total_seconds() / 60
                if minutes >= config.IDLE_MINUTES:
                    open_("EXCESS_IDLE", f"Idling for {minutes:.0f} min")
        return events, made_outbox

    # ---- ERP integration (outbox delivery) -------------------------------------------
    def _erp(self, method, path, body=None):
        req = urllib.request.Request(
            self.erp_url + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "X-API-Key": self.erp_key})
        try:
            with urllib.request.urlopen(req, timeout=2) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def flush_outbox(self):
        """Send pending work orders to the ERP. Safe to call at any time and from several threads."""
        if not self._flush_lock.acquire(blocking=False):
            return 0
        sent = 0
        try:
            with self._lock, connect(self.path) as c:
                pending = c.execute(
                    "SELECT o.id AS oid, a.id AS aid, a.rule, a.detail, a.opened_at, e.id AS eid, e.name, e.erp_asset_no"
                    " FROM outbox o JOIN alerts a ON a.id=o.alert_id JOIN equipment e ON e.id=a.equipment_id"
                    " WHERE o.synced_at IS NULL ORDER BY o.id LIMIT 25").fetchall()
            for p in pending:
                spec = RULES[p["rule"]]
                body = {"external_ref": f"ALERT-{p['aid']}", "asset_no": p["erp_asset_no"],   # equipment id -> ERP asset
                        "title": f"{spec['title']}: {p['name']}", "priority": spec["priority"],
                        "description": f"{spec['description']}. {p['detail']}.", "requested_at": p["opened_at"]}
                try:
                    status, resp = self._erp("POST", "/work-orders", body)
                except OSError as e:                      # ERP down / timeout: keep it queued
                    self._outbox_failed(p["oid"], f"ERP unreachable: {e}")
                    continue
                if status in (200, 201):
                    with self._lock, connect(self.path) as c:
                        c.execute("UPDATE outbox SET synced_at=?, last_error=NULL, attempts=attempts+1 WHERE id=?",
                                  (utc_iso(self.clock()), p["oid"]))
                        c.execute("UPDATE alerts SET work_order_ref=? WHERE id=?", (resp.get("id"), p["aid"]))
                    sent += 1
                    self.publish({"type": "work_order", "work_order": resp.get("id"), "equipment_id": p["eid"]})
                else:
                    self._outbox_failed(p["oid"], f"ERP answered {status}: {resp.get('error', '')}")
        finally:
            self._flush_lock.release()
        return sent

    def _outbox_failed(self, outbox_id, error):
        with self._lock, connect(self.path) as c:
            c.execute("UPDATE outbox SET attempts=attempts+1, last_error=? WHERE id=?", (error, outbox_id))

    def complete_work_order(self, wo_id):
        status, resp = self._erp("POST", f"/work-orders/{wo_id}/complete", {})
        if status == 200:
            self.publish({"type": "work_order_completed", "work_order": wo_id})
            if self.on_work_order_completed:
                asset = resp.get("asset_no")
                with self._lock, connect(self.path) as c:
                    row = c.execute("SELECT id FROM equipment WHERE erp_asset_no=?", (asset,)).fetchone()
                if row:
                    self.on_work_order_completed(row["id"])
        return status, resp

    # ---- read models for the dashboard and exports ----------------------------------------
    def _rows(self, sql, args=()):
        with self._lock, connect(self.path) as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def fleet(self):
        rows = self._rows(
            "SELECT e.id, e.name, e.type, e.temp_limit_c, e.fuel_low_pct, t.ts, t.engine_temp_c, t.fuel_pct,"
            " t.engine_hours, t.lat, t.lon, t.speed_kph, t.engine_on,"
            " (SELECT COUNT(*) FROM alerts a WHERE a.equipment_id=e.id AND a.closed_at IS NULL) AS open_alerts,"
            " (SELECT GROUP_CONCAT(rule) FROM alerts a WHERE a.equipment_id=e.id AND a.closed_at IS NULL) AS rules"
            " FROM equipment e LEFT JOIN telemetry t ON t.id = (SELECT id FROM telemetry WHERE equipment_id=e.id"
            " ORDER BY ts DESC LIMIT 1) ORDER BY e.id")
        now = self.clock()
        for r in rows:
            if r["ts"] is None:
                r["state"], r["age_s"] = "no data", None
                continue
            r["age_s"] = max(0, round(now - parse_ts(r["ts"]).timestamp()))
            if r["age_s"] > config.OFFLINE_AFTER_S:
                r["state"] = "offline"
            elif not r["engine_on"]:
                r["state"] = "stopped"
            elif r["type"] == "pump":
                r["state"] = "running"
            else:
                r["state"] = "idle" if r["speed_kph"] == 0 else "moving"
            r["rules"] = r["rules"].split(",") if r["rules"] else []
        return rows

    def alerts(self, open_only=False, limit=50):
        where = "WHERE a.closed_at IS NULL" if open_only else ""
        return self._rows(
            "SELECT a.id, a.equipment_id, e.name, a.rule, a.severity, a.detail, a.opened_at, a.closed_at, a.work_order_ref"
            f" FROM alerts a JOIN equipment e ON e.id=a.equipment_id {where} ORDER BY a.opened_at DESC, a.id DESC LIMIT ?",
            (limit,))

    def history(self, equipment_id, minutes=30, limit=600):
        """Recent readings for one machine, oldest first (for trails and sparklines)."""
        rows = self._rows(
            "SELECT ts, engine_temp_c, fuel_pct, lat, lon, speed_kph FROM telemetry WHERE equipment_id=? AND ts >= ?"
            " ORDER BY ts DESC LIMIT ?",
            (equipment_id, utc_iso(self.clock() - minutes * 60), limit))
        return rows[::-1]

    def rejected(self, limit=20):
        return self._rows("SELECT received_at, equipment_id, reason FROM rejected ORDER BY id DESC LIMIT ?", (limit,))

    def work_orders(self):
        """Work orders live in the ERP; ask it, and tag each with the machine it belongs to."""
        try:
            status, resp = self._erp("GET", "/work-orders")
        except OSError:
            return None
        if status != 200:
            return None
        by_asset = {r["erp_asset_no"]: r["id"] for r in self._rows("SELECT id, erp_asset_no FROM equipment")}
        for wo in resp["work_orders"]:
            wo["equipment_id"] = by_asset.get(wo["asset_no"])
        return resp["work_orders"]

    def stats(self):
        s = self._rows(
            "SELECT (SELECT COUNT(*) FROM telemetry) AS readings, (SELECT COUNT(*) FROM rejected) AS rejected,"
            " (SELECT COUNT(*) FROM duplicates) AS duplicates,"
            " (SELECT COUNT(*) FROM alerts WHERE closed_at IS NULL) AS open_alerts,"
            " (SELECT COUNT(*) FROM alerts) AS total_alerts,"
            " (SELECT COUNT(*) FROM outbox WHERE synced_at IS NULL) AS pending_sync")[0]
        fleet = self.fleet()
        s["equipment"] = len(fleet)
        s["online"] = sum(1 for f in fleet if f["state"] not in ("offline", "no data"))
        total = s["readings"] + s["rejected"] + s["duplicates"]
        s["data_quality_pct"] = round(100 * s["readings"] / total, 1) if total else 100.0
        return s
