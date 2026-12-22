"""Telemetry ingestion, rules engine, state tracking and ERP integration layer.

ingest() is one SQLite transaction:  validate -> duplicate check -> store reading -> track equipment state
-> evaluate rules -> open/close alerts -> queue work orders in an outbox.  A separate flush step delivers
the outbox to the ERP over HTTP, so a slow or offline ERP never loses a work order and never blocks ingestion.

Delivery guarantee (accurate wording): at-least-once delivery from the outbox, made effectively-once by the
ERP deduplicating on the idempotency key (`external_ref`). If the ERP processes a request but the response is
lost, the retry returns the original work order instead of creating a second one.
"""
import json
import math
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

from . import config
from .db import OPS_SCHEMA, SCHEMA_VERSION, connect, epoch_of, utc_iso, utc_iso_ms

# id, name, type, erp asset, temp limit C, low-fuel %, commissioned (synthetic), tank L, nominal payload t
EQUIPMENT = [
    ("HT-01", "Haul truck 01", "haul_truck", "AST-10001", 105, 15, "2019-03-14", 3000, 220),
    ("HT-02", "Haul truck 02", "haul_truck", "AST-10002", 105, 15, "2019-03-14", 3000, 220),
    ("HT-03", "Haul truck 03", "haul_truck", "AST-10003", 105, 15, "2020-08-02", 3000, 220),
    ("HT-04", "Haul truck 04", "haul_truck", "AST-10004", 105, 15, "2021-01-20", 3000, 220),
    ("HT-05", "Haul truck 05", "haul_truck", "AST-10005", 105, 15, "2022-05-09", 3000, 220),
    ("PU-01", "Dewatering pump 01", "pump", "AST-10006", 90, 20, "2020-11-30", 600, None),
    ("PU-02", "Dewatering pump 02", "pump", "AST-10007", 90, 20, "2021-06-18", 600, None),
    ("LD-01", "Wheel loader 01", "loader", "AST-10008", 100, 15, "2018-09-25", 1200, None),
    ("EX-01", "Excavator 01", "excavator", "AST-10009", 100, 15, "2018-02-11", 2500, None),
    ("EX-02", "Excavator 02", "excavator", "AST-10010", 100, 15, "2020-02-27", 2500, None),
    ("WT-01", "Water truck 01", "water_truck", "AST-10011", 105, 15, "2021-09-06", 1500, None),
    ("DZ-01", "Dozer 01", "dozer", "AST-10012", 100, 15, "2019-10-21", 1000, None),
]
TYPE_LABEL = {"haul_truck": "Haul truck", "excavator": "Excavator", "loader": "Wheel loader", "pump": "Dewatering pump",
              "water_truck": "Water truck", "dozer": "Dozer"}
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
IDLE_TYPES = ("haul_truck", "loader", "excavator", "dozer", "water_truck")   # pumps are meant to run in place

LIMITS = {  # field: (min, max)
    "engine_temp_c": (-40, 150), "fuel_pct": (0, 100), "engine_hours": (0, 200000),
    "lat": (-45, -9), "lon": (112, 154), "speed_kph": (0, 120),
}

DEFAULT_SETTINGS = {
    "shifts": {"day": {"start": "06:00", "end": "18:00"}, "night": {"start": "18:00", "end": "06:00"}, "tz_offset_h": 8},
    "production": {"target_t_per_shift": 46000},
    "finance": {
        "currency": "AUD", "fuel_price_per_l": 1.85, "labour_rate_per_h": 135.0, "margin_per_t": 4.5,
        "operating_cost_per_h": {"haul_truck": 420, "excavator": 560, "loader": 310, "pump": 85, "water_truck": 150, "dozer": 260},
        "budget_per_day": {"fuel": 64000, "maintenance": 6000, "operating": 94000},
    },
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


def dq_classify(reason):
    """Map a rejection reason to a data-quality rule and severity."""
    r = reason or ""
    if "out of range" in r:
        return "VALUE_OUT_OF_RANGE", "medium"
    if "unknown equipment" in r:
        return "UNKNOWN_EQUIPMENT", "high"
    if r.startswith("ts ") or "timestamp" in r:
        return "INVALID_TIMESTAMP", "medium"
    if "engine_hours" in r or "speed above 0" in r:
        return "INCONSISTENT_READING", "high"
    if "different reading already exists" in r:
        return "CONFLICTING_DUPLICATE", "high"
    if "ERP" in r:
        return "ERP_MAPPING_FAILED", "high"
    return "MISSING_OR_INVALID_FIELD", "medium"


def derive_state(eq_type, r):
    """Operating state from one reading. Pumps work in place, so engine-on means operating."""
    if not r["engine_on"]:
        return "down"
    if eq_type == "pump":
        return "operating"
    return "operating" if r["speed_kph"] > 0 else "idle"


class Ops:
    def __init__(self, db_path, erp_url, erp_key=config.ERP_API_KEY, clock=time.time, auto_flush=True):
        self.path, self.erp_url, self.erp_key = db_path, erp_url.rstrip("/"), erp_key
        self.clock, self.auto_flush = clock, auto_flush
        self.sim = None                 # set by app.py so the dashboard can trigger demo faults
        self.on_work_order_completed = None
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._subs, self._subs_lock = set(), threading.Lock()
        self._wo_cache = (0.0, None)
        self._check_schema()
        with connect(db_path) as c:
            c.executescript(OPS_SCHEMA)
            c.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            c.executemany(
                "INSERT OR IGNORE INTO equipment VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(i, n, t, SITE, a, tl, fl, cd, tk, pl) for i, n, t, a, tl, fl, cd, tk, pl in EQUIPMENT])

    def _check_schema(self):
        with connect(self.path) as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "equipment" in tables:
                ver = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if "meta" in tables else None
                if not ver or int(ver[0]) != SCHEMA_VERSION:
                    raise RuntimeError(f"{self.path} was created by an older version (expected schema {SCHEMA_VERSION}). "
                                       "It only holds synthetic data: move or delete the data/ folder and start again.")

    # ---- live events -------------------------------------------------------
    def subscribe(self):
        q = queue.Queue(maxsize=2000)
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
                try:
                    q.put_nowait(event)
                except queue.Full:       # slow consumer: drop rather than grow without bound
                    pass

    def subscriber_count(self):
        with self._subs_lock:
            return len(self._subs)

    # ---- settings --------------------------------------------------------------
    def settings(self):
        out = json.loads(json.dumps(DEFAULT_SETTINGS))
        with connect(self.path) as c:
            for r in c.execute("SELECT key, value FROM settings"):
                out[r["key"]] = json.loads(r["value"])
        return out

    def set_setting(self, key, value, actor):
        if key not in DEFAULT_SETTINGS:
            raise ValueError("unknown setting")
        with self._lock, connect(self.path) as c:
            c.execute("INSERT INTO settings(key, value, updated_at, updated_by) VALUES (?,?,?,?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                      (key, json.dumps(value), utc_iso(self.clock()), actor))

    # ---- data-quality register ------------------------------------------------------
    def _dq_upsert(self, c, equipment_id, source, rule, severity, when):
        day = when[:10]
        c.execute(
            "INSERT INTO dq_issues(day, equipment_id, source, rule, severity, detected_at, last_seen_at)"
            " VALUES (?,?,?,?,?,?,?) ON CONFLICT(equipment_id, rule, day) DO UPDATE SET"
            " occurrences=occurrences+1, last_seen_at=excluded.last_seen_at,"
            " status=CASE WHEN status='resolved' THEN 'open' ELSE status END",
            (day, equipment_id or "UNKNOWN", source, rule, severity, when, when))

    def _reject(self, c, equipment_id, reason, payload):
        now = utc_iso(self.clock())
        c.execute("INSERT INTO rejected(received_at, equipment_id, reason, payload) VALUES (?,?,?,?)",
                  (now, equipment_id, reason, json.dumps(payload, default=str)[:2000]))
        rule, sev = dq_classify(reason)
        self._dq_upsert(c, equipment_id, "telemetry-api", rule, sev, now)
        self.publish({"type": "rejected", "equipment_id": equipment_id, "reason": reason})

    def _ievent(self, c, corr, alert_id, step, status="ok", detail=""):
        c.execute("INSERT INTO integration_events(correlation_id, alert_id, step, status, at, detail) VALUES (?,?,?,?,?,?)",
                  (corr, alert_id, step, status, utc_iso_ms(self.clock()), detail[:300]))

    # ---- ingestion -----------------------------------------------------------------
    def ingest(self, payload):
        """Returns (http_status, body).
        201 accepted | 200 duplicate (ignored) | 400 invalid | 404 unknown equipment | 409 conflicting duplicate"""
        clean, err = validate(payload, self.clock())
        if err:
            eid = payload.get("equipment_id") if isinstance(payload, dict) and isinstance(payload.get("equipment_id"), str) else None
            with self._lock, connect(self.path) as c:
                self._reject(c, eid, err, payload)
            return 400, {"status": "rejected", "error": err, "code": "VALIDATION_FAILED"}

        events, outbox_created = [], False
        with self._lock, connect(self.path) as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                eq = c.execute("SELECT * FROM equipment WHERE id=?", (clean["equipment_id"],)).fetchone()
                if not eq:
                    self._reject(c, clean["equipment_id"], "unknown equipment", payload)
                    c.execute("COMMIT")
                    return 404, {"status": "rejected", "error": "unknown equipment", "code": "UNKNOWN_EQUIPMENT"}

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
                    return 409, {"status": "rejected", "error": reason, "code": "CONFLICTING_DUPLICATE"}

                # engine hours are a running total: they can never go backwards
                prev = c.execute("SELECT ts, engine_hours FROM telemetry WHERE equipment_id=? AND ts<? ORDER BY ts DESC LIMIT 1",
                                 (clean["equipment_id"], clean["ts"])).fetchone()
                nxt = c.execute("SELECT engine_hours FROM telemetry WHERE equipment_id=? AND ts>? ORDER BY ts LIMIT 1",
                                (clean["equipment_id"], clean["ts"])).fetchone()
                if (prev and clean["engine_hours"] < prev["engine_hours"] - 0.01) or \
                   (nxt and clean["engine_hours"] > nxt["engine_hours"] + 0.01):
                    reason = "engine_hours is inconsistent with neighbouring readings (cannot go backwards)"
                    self._reject(c, clean["equipment_id"], reason, payload)
                    c.execute("COMMIT")
                    return 400, {"status": "rejected", "error": reason, "code": "INCONSISTENT_READING"}

                cur = c.execute(
                    "INSERT INTO telemetry(equipment_id, ts, engine_temp_c, fuel_pct, engine_hours, lat, lon,"
                    " speed_kph, engine_on, received_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (clean["equipment_id"], clean["ts"], clean["engine_temp_c"], clean["fuel_pct"],
                     clean["engine_hours"], clean["lat"], clean["lon"], clean["speed_kph"],
                     int(clean["engine_on"]), utc_iso(self.clock())))
                tid = cur.lastrowid
                newer = c.execute("SELECT 1 FROM telemetry WHERE equipment_id=? AND ts>? LIMIT 1",
                                  (eq["id"], clean["ts"])).fetchone()
                if not newer:     # late/out-of-order readings are stored, but don't re-judge current state
                    self._track_state(c, eq, clean, prev["ts"] if prev else None)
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

    def ingest_cycle(self, p):
        """A completed haul cycle reported by the fleet management system. Returns (status, body)."""
        if not isinstance(p, dict):
            return 400, {"status": "rejected", "error": "body must be a JSON object", "code": "VALIDATION_FAILED"}
        try:
            end = parse_ts(p.get("cycle_end"))
        except (ValueError, TypeError):
            return 400, {"status": "rejected", "error": "cycle_end must be an ISO-8601 timestamp with a timezone", "code": "VALIDATION_FAILED"}
        for f, lo, hi in (("cycle_s", 60, 7200), ("payload_t", 1, 400)):
            v = p.get(f)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
                return 400, {"status": "rejected", "error": f"{f} must be a number between {lo} and {hi}", "code": "VALIDATION_FAILED"}
        if p.get("material") not in ("ore", "waste") or not isinstance(p.get("route"), str) or not p["route"][:40]:
            return 400, {"status": "rejected", "error": "material must be ore or waste, and route is required", "code": "VALIDATION_FAILED"}
        if end.timestamp() > self.clock() + config.MAX_FUTURE_S:
            return 400, {"status": "rejected", "error": "cycle_end is in the future", "code": "VALIDATION_FAILED"}
        with self._lock, connect(self.path) as c:
            eq = c.execute("SELECT type FROM equipment WHERE id=?", (p.get("equipment_id"),)).fetchone()
            if not eq or eq["type"] != "haul_truck":
                return 404, {"status": "rejected", "error": "unknown haul truck", "code": "UNKNOWN_EQUIPMENT"}
            try:
                c.execute("INSERT INTO haul_cycles(equipment_id, cycle_end, cycle_s, payload_t, material, route, received_at)"
                          " VALUES (?,?,?,?,?,?,?)", (p["equipment_id"], end.strftime("%Y-%m-%dT%H:%M:%SZ"), float(p["cycle_s"]),
                                                      float(p["payload_t"]), p["material"], p["route"][:40], utc_iso(self.clock())))
            except Exception as e:
                if "UNIQUE" in str(e):
                    return 200, {"status": "duplicate"}
                raise
        self.publish({"type": "cycle", "equipment_id": p["equipment_id"]})
        return 201, {"status": "accepted"}

    # ---- equipment state (downtime, idle and productive time come from these intervals) -----------
    def _track_state(self, c, eq, r, prev_ts):
        state = derive_state(eq["type"], r)
        open_ = c.execute("SELECT id, state FROM state_log WHERE equipment_id=? AND ended_at IS NULL", (eq["id"],)).fetchone()
        if open_ and prev_ts and epoch_of(r["ts"]) - epoch_of(prev_ts) > config.NO_DATA_GAP_S:
            # telemetry went quiet: close the earlier interval at the last reading and record the gap explicitly
            c.execute("UPDATE state_log SET ended_at=? WHERE id=?", (prev_ts, open_["id"]))
            c.execute("INSERT INTO state_log(equipment_id, state, started_at, ended_at) VALUES (?,?,?,?)",
                      (eq["id"], "no_data", prev_ts, r["ts"]))
            open_ = None
        if open_ and open_["state"] == state:
            return
        if open_:
            c.execute("UPDATE state_log SET ended_at=? WHERE id=?", (r["ts"], open_["id"]))
        c.execute("INSERT INTO state_log(equipment_id, state, started_at) VALUES (?,?,?)", (eq["id"], state, r["ts"]))

    # ---- rules ---------------------------------------------------------------------------
    def _evaluate(self, c, eq, r, tid):
        """Run the rules for one stored reading. Returns (events, outbox_created)."""
        events, made_outbox = [], False

        def is_open(rule):
            return c.execute("SELECT 1 FROM alerts WHERE equipment_id=? AND rule=? AND closed_at IS NULL",
                             (eq["id"], rule)).fetchone() is not None

        def open_(rule, detail):
            nonlocal made_outbox
            spec = RULES[rule]
            corr = "corr-" + uuid.uuid4().hex[:12]
            cur = c.execute("INSERT INTO alerts(equipment_id, rule, severity, detail, opened_at, telemetry_id, correlation_id)"
                            " VALUES (?,?,?,?,?,?,?)", (eq["id"], rule, spec["severity"], detail, r["ts"], tid, corr))
            aid = cur.lastrowid
            self._ievent(c, corr, aid, "telemetry_received", "ok", f"{eq['id']} reading {r['ts']}")
            self._ievent(c, corr, aid, "data_validated", "ok", "range, type, timestamp and consistency checks passed")
            self._ievent(c, corr, aid, "rule_triggered", "ok", f"{rule}: {detail}")
            self._ievent(c, corr, aid, "alert_created", "ok", f"alert #{aid} ({spec['severity']})")
            if spec["work_order"]:
                self._ievent(c, corr, aid, "erp_asset_mapped", "ok", f"{eq['id']} -> {eq['erp_asset_no']}")
                c.execute("INSERT INTO outbox(alert_id, correlation_id, idempotency_key, created_at) VALUES (?,?,?,?)",
                          (aid, corr, f"ALERT-{aid}", utc_iso(self.clock())))
                self._ievent(c, corr, aid, "outbox_event_created", "ok", f"idempotency key ALERT-{aid}")
                made_outbox = True
            events.append({"type": "alert_opened", "alert_id": aid, "equipment_id": eq["id"],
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
    def _erp(self, method, path, body=None, correlation=None, idempotency=None):
        headers = {"Content-Type": "application/json", "X-API-Key": self.erp_key}
        if correlation:
            headers["X-Correlation-ID"] = correlation
        if idempotency:
            headers["Idempotency-Key"] = idempotency
        req = urllib.request.Request(self.erp_url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=2) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    @staticmethod
    def _err_text(resp):
        e = resp.get("error", "") if isinstance(resp, dict) else ""
        return f"{e.get('code')}: {e.get('message')}" if isinstance(e, dict) else str(e)

    def flush_outbox(self, respect_backoff=False, limit=25):
        """Deliver pending work orders to the ERP. Safe to call at any time and from several threads.
        respect_backoff=True (used by the background retry loop) skips events whose retry time has not arrived."""
        if not self._flush_lock.acquire(blocking=False):
            return 0
        sent = 0
        try:
            sql = ("SELECT o.id AS oid, o.attempts, o.correlation_id, o.idempotency_key, a.id AS aid, a.rule, a.detail,"
                   " a.opened_at, e.id AS eid, e.name, e.erp_asset_no FROM outbox o JOIN alerts a ON a.id=o.alert_id"
                   " JOIN equipment e ON e.id=a.equipment_id WHERE o.status='pending'")
            args = []
            if respect_backoff:
                sql += " AND o.next_attempt_at <= ?"
                args.append(self.clock())
            with self._lock, connect(self.path) as c:
                pending = c.execute(sql + " ORDER BY o.id LIMIT ?", (*args, limit)).fetchall()
            for p in pending:
                spec = RULES[p["rule"]]
                body = {"external_ref": p["idempotency_key"], "asset_no": p["erp_asset_no"],   # equipment id -> ERP asset
                        "title": f"{spec['title']}: {p['name']}", "priority": spec["priority"], "category": "corrective",
                        "description": f"{spec['description']}. {p['detail']}.", "requested_at": p["opened_at"]}
                t0 = time.perf_counter()
                with self._lock, connect(self.path) as c:
                    self._ievent(c, p["correlation_id"], p["aid"], "erp_request_submitted", "ok",
                                 f"POST /v1/work-orders attempt {p['attempts'] + 1}")
                try:
                    status, resp = self._erp("POST", "/v1/work-orders", body, p["correlation_id"], p["idempotency_key"])
                except OSError as e:                      # ERP down / timeout / response lost: keep it queued
                    self._delivery_failed(p, f"ERP unreachable or response lost: {type(e).__name__}", True, (time.perf_counter() - t0) * 1000)
                    continue
                ms = (time.perf_counter() - t0) * 1000
                if status in (200, 201):
                    with self._lock, connect(self.path) as c:
                        c.execute("UPDATE outbox SET status='sent', synced_at=?, last_error=NULL, attempts=attempts+1,"
                                  " last_attempt_at=?, api_ms=? WHERE id=?",
                                  (utc_iso(self.clock()), utc_iso(self.clock()), ms, p["oid"]))
                        c.execute("UPDATE alerts SET work_order_ref=? WHERE id=?", (resp.get("id"), p["aid"]))
                        note = "ERP returned the existing work order (duplicate request ignored)" if resp.get("replay") else "work order created"
                        self._ievent(c, p["correlation_id"], p["aid"], "work_order_confirmed", "ok", f"{resp.get('id')}: {note}; {ms:.0f} ms")
                        self._ievent(c, p["correlation_id"], p["aid"], "analytics_updated", "ok", "maintenance and downtime metrics now include this job")
                    self._wo_cache = (0.0, None)
                    sent += 1
                    self.publish({"type": "work_order", "work_order": resp.get("id"), "equipment_id": p["eid"]})
                else:
                    retryable = status >= 500 or status == 429
                    self._delivery_failed(p, f"ERP answered {status}: {self._err_text(resp)}", retryable, ms, status)
        finally:
            self._flush_lock.release()
        return sent

    def _delivery_failed(self, p, error, retryable, ms, status=None):
        attempts = p["attempts"] + 1
        now = self.clock()
        dead = (not retryable) or attempts >= config.OUTBOX_MAX_ATTEMPTS
        delay = min(config.OUTBOX_BACKOFF_MAX_S, config.OUTBOX_BACKOFF_BASE_S * 2 ** (attempts - 1))
        with self._lock, connect(self.path) as c:
            if dead:
                c.execute("UPDATE outbox SET status='dead', attempts=?, last_error=?, last_attempt_at=?, api_ms=?, dead_at=? WHERE id=?",
                          (attempts, error, utc_iso(now), ms, utc_iso(now), p["oid"]))
                why = "not retryable" if not retryable else f"gave up after {attempts} attempts"
                self._ievent(c, p["correlation_id"], p["aid"], "dead_lettered", "failed", f"{error} ({why})")
                if status == 422:
                    self._dq_upsert(c, p["eid"], "erp-integration", "ERP_MAPPING_FAILED", "high", utc_iso(now))
                self.publish({"type": "integration_dead", "equipment_id": p["eid"]})
            else:
                c.execute("UPDATE outbox SET attempts=?, last_error=?, last_attempt_at=?, api_ms=?, next_attempt_at=? WHERE id=?",
                          (attempts, error, utc_iso(now), ms, now + delay, p["oid"]))
                self._ievent(c, p["correlation_id"], p["aid"], "erp_request_failed", "retry",
                             f"{error}; retry {attempts + 1} in {delay:.0f}s")

    def replay_dead_letter(self, outbox_id, actor="system"):
        """Controlled replay: put one dead-lettered event back in the queue. The idempotency key is unchanged,
        so replaying an event the ERP already processed cannot create a second work order."""
        with self._lock, connect(self.path) as c:
            row = c.execute("SELECT o.*, a.id AS aid FROM outbox o JOIN alerts a ON a.id=o.alert_id WHERE o.id=?", (outbox_id,)).fetchone()
            if not row:
                raise LookupError("integration event not found")
            if row["status"] != "dead":
                raise ValueError("only dead-lettered events can be replayed")
            c.execute("UPDATE outbox SET status='pending', attempts=0, next_attempt_at=0, dead_at=NULL WHERE id=?", (outbox_id,))
            self._ievent(c, row["correlation_id"], row["aid"], "replay_requested", "info", f"replayed by {actor}")
        return self.flush_outbox()

    def reconcile(self):
        """Source-to-target reconciliation: every alert that needs a work order should have exactly one in the ERP."""
        wos = self.work_orders(fresh=True)
        if wos is None:
            return None
        by_ref = {w["external_ref"]: w for w in wos if w.get("category") == "corrective"}
        with self._lock, connect(self.path) as c:
            exp = c.execute("SELECT o.id AS oid, o.status, o.attempts, o.idempotency_key, a.id AS aid, a.equipment_id, a.rule,"
                            " a.work_order_ref, e.erp_asset_no FROM outbox o JOIN alerts a ON a.id=o.alert_id"
                            " JOIN equipment e ON e.id=a.equipment_id").fetchall()
        matched, missing, mismatched = 0, [], []
        keys = set()
        for r in exp:
            keys.add(r["idempotency_key"])
            w = by_ref.get(r["idempotency_key"])
            if w is None:
                missing.append({"alert_id": r["aid"], "equipment_id": r["equipment_id"], "status": r["status"], "attempts": r["attempts"]})
            elif w["asset_no"] != r["erp_asset_no"] or r["work_order_ref"] != w["id"]:
                mismatched.append({"alert_id": r["aid"], "expected_asset": r["erp_asset_no"], "erp_asset": w["asset_no"],
                                   "alert_wo": r["work_order_ref"], "erp_wo": w["id"]})
            else:
                matched += 1
        orphans = [{"work_order": w["id"], "external_ref": w["external_ref"]} for ref, w in by_ref.items() if ref not in keys]
        return {"expected": len(exp), "matched": matched, "missing_in_erp": missing, "mismatched": mismatched,
                "orphans_in_erp": orphans, "reconciled": not (missing or mismatched or orphans),
                "checked_at": utc_iso(self.clock())}

    def integration_summary(self):
        with self._lock, connect(self.path) as c:
            s = dict(c.execute(
                "SELECT COALESCE(SUM(status='sent'),0) AS sent, COALESCE(SUM(status='pending'),0) AS pending,"
                " COALESCE(SUM(status='dead'),0) AS dead, COALESCE(SUM(attempts),0) AS attempts,"
                " COALESCE(SUM(CASE WHEN status='sent' THEN attempts-1 ELSE attempts END),0) AS retries,"
                " AVG(CASE WHEN api_ms IS NOT NULL THEN api_ms END) AS avg_ms, MAX(synced_at) AS last_sync FROM outbox").fetchone())
            s["failed_attempts"] = c.execute("SELECT COUNT(*) FROM integration_events WHERE step IN ('erp_request_failed','dead_lettered')").fetchone()[0]
            unmapped = c.execute("SELECT COUNT(*) FROM equipment WHERE erp_asset_no IS NULL OR erp_asset_no=''").fetchone()[0]
        total = s["sent"] + s["dead"]
        s["success_rate_pct"] = round(100 * s["sent"] / total, 1) if total else None
        s["avg_ms"] = round(s["avg_ms"], 1) if s["avg_ms"] is not None else None
        s["unmapped_equipment"] = unmapped
        try:
            status, _ = self._erp("GET", "/health")
            s["erp_status"] = "online" if status == 200 else "degraded"
        except OSError:
            s["erp_status"] = "unreachable"
        return s

    def integration_events(self, correlation_id=None, limit=200):
        if correlation_id:
            return self._rows("SELECT * FROM integration_events WHERE correlation_id=? ORDER BY id", (correlation_id,))
        return self._rows("SELECT * FROM integration_events ORDER BY id DESC LIMIT ?", (limit,))

    def outbox_rows(self, status=None, limit=100):
        sql = ("SELECT o.id, o.status, o.attempts, o.last_error, o.correlation_id, o.idempotency_key, o.created_at, o.synced_at,"
               " o.api_ms, o.next_attempt_at, a.equipment_id, a.rule, a.work_order_ref FROM outbox o JOIN alerts a ON a.id=o.alert_id")
        args = ()
        if status:
            sql, args = sql + " WHERE o.status=?", (status,)
        return self._rows(sql + " ORDER BY o.id DESC LIMIT ?", (*args, limit))

    def acknowledge_work_order(self, wo_id):
        status, resp = self._erp("POST", f"/v1/work-orders/{wo_id}/acknowledge", {})
        self._wo_cache = (0.0, None)
        if status == 200:
            self.publish({"type": "work_order_acknowledged", "work_order": wo_id})
        return status, resp

    def complete_work_order(self, wo_id, labour_hours=None, material_cost=None):
        body = {k: v for k, v in (("labour_hours", labour_hours), ("material_cost", material_cost)) if v is not None}
        status, resp = self._erp("POST", f"/v1/work-orders/{wo_id}/complete", body)
        self._wo_cache = (0.0, None)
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
            r["type_label"] = TYPE_LABEL[r["type"]]
            r["rules"] = r["rules"].split(",") if r["rules"] else []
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
        return rows

    def alerts(self, open_only=False, limit=50):
        where = "WHERE a.closed_at IS NULL" if open_only else ""
        return self._rows(
            "SELECT a.id, a.equipment_id, e.name, a.rule, a.severity, a.detail, a.opened_at, a.closed_at, a.work_order_ref,"
            " a.correlation_id FROM alerts a JOIN equipment e ON e.id=a.equipment_id"
            f" {where} ORDER BY a.opened_at DESC, a.id DESC LIMIT ?", (limit,))

    def history(self, equipment_id, minutes=30, limit=600):
        """Recent readings for one machine, oldest first (for trails and sparklines)."""
        rows = self._rows(
            "SELECT ts, engine_temp_c, fuel_pct, lat, lon, speed_kph, engine_on FROM telemetry WHERE equipment_id=? AND ts >= ?"
            " ORDER BY ts DESC LIMIT ?",
            (equipment_id, utc_iso(self.clock() - minutes * 60), limit))
        return rows[::-1]

    def rejected(self, limit=20, offset=0):
        return self._rows("SELECT id, received_at, equipment_id, reason FROM rejected ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))

    def work_orders(self, fresh=False):
        """Work orders live in the ERP; ask it (cached for a few seconds), and tag each with its machine."""
        t, cached = self._wo_cache
        if cached is not None and not fresh and time.time() - t < 3:
            return cached
        try:
            status, resp = self._erp("GET", "/v1/work-orders")
        except OSError:
            return None
        if status != 200:
            return None
        by_asset = {r["erp_asset_no"]: r["id"] for r in self._rows("SELECT id, erp_asset_no FROM equipment")}
        for wo in resp["work_orders"]:
            wo["equipment_id"] = by_asset.get(wo["asset_no"])
        self._wo_cache = (time.time(), resp["work_orders"])
        return resp["work_orders"]

    def stats(self):
        s = self._rows(
            "SELECT (SELECT COUNT(*) FROM telemetry) AS readings, (SELECT COUNT(*) FROM rejected) AS rejected,"
            " (SELECT COUNT(*) FROM duplicates) AS duplicates,"
            " (SELECT COUNT(*) FROM alerts WHERE closed_at IS NULL) AS open_alerts,"
            " (SELECT COUNT(*) FROM alerts) AS total_alerts,"
            " (SELECT COUNT(*) FROM outbox WHERE status='pending') AS pending_sync,"
            " (SELECT COUNT(*) FROM outbox WHERE status='dead') AS dead_letters")[0]
        fleet = self.fleet()
        s["equipment"] = len(fleet)
        s["online"] = sum(1 for f in fleet if f["state"] not in ("offline", "no data"))
        total = s["readings"] + s["rejected"] + s["duplicates"]
        s["data_quality_pct"] = round(100 * s["readings"] / total, 1) if total else 100.0
        return s
