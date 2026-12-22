"""Simulated ERP / maintenance system (think SAP PM or Maximo). Separate service, own database.

The ERP knows machines by *asset number*, not by the telemetry system's equipment id.
Work orders are created idempotently using the caller's `external_ref` (the idempotency key).
The API is versioned (/v1/...). A chaos switchboard lets scenarios simulate outages and lost responses.
"""
import threading

from . import config
from .db import ERP_SCHEMA, connect, epoch_of, utc_iso

ASSETS = {f"AST-{10001 + i}": d for i, d in enumerate([
    "Haul truck 01", "Haul truck 02", "Haul truck 03", "Haul truck 04", "Haul truck 05",
    "Dewatering pump 01", "Dewatering pump 02", "Wheel loader 01",
    "Excavator 01", "Excavator 02", "Water truck 01", "Dozer 01"])}
PRIORITIES = {"low", "medium", "high"}
SLA_HOURS = {"high": 4, "medium": 24, "low": 72}         # due time = created + SLA
CATEGORIES = {"corrective", "planned"}


class Erp:
    def __init__(self, path, api_key=None):
        self.path = path
        self.api_key = api_key or config.ERP_API_KEY
        self._lock = threading.Lock()
        self.chaos = {"down": False, "drop_responses": 0}      # scenario controls, never set in normal running
        with connect(self.path) as c:
            c.executescript(ERP_SCHEMA)
            c.executemany("INSERT OR IGNORE INTO assets VALUES (?,?)", ASSETS.items())

    @staticmethod
    def _err(code, message):
        return {"error": {"code": code, "message": message}}

    def create_work_order(self, body, correlation_id=None):
        """Returns (http_status, body). 201 created, 200 already existed, 400/422 rejected."""
        if not isinstance(body, dict):
            return 400, self._err("INVALID_BODY", "body must be a JSON object")
        for f in ("external_ref", "asset_no", "title", "priority"):
            if not isinstance(body.get(f), str) or not body[f].strip():
                return 400, self._err("MISSING_FIELD", f"{f} is required")
        if body["priority"] not in PRIORITIES:
            return 400, self._err("INVALID_PRIORITY", "priority must be low, medium or high")
        category = body.get("category", "corrective")
        if category not in CATEGORIES:
            return 400, self._err("INVALID_CATEGORY", "category must be corrective or planned")
        desc = body.get("description") if isinstance(body.get("description"), str) else ""
        created = body.get("requested_at") if isinstance(body.get("requested_at"), str) else utc_iso()
        try:
            due = utc_iso(epoch_of(created) + SLA_HOURS[body["priority"]] * 3600)
        except ValueError:
            return 400, self._err("INVALID_TIMESTAMP", "requested_at must be ISO-8601")
        with self._lock, connect(self.path) as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                existing = c.execute("SELECT * FROM work_orders WHERE external_ref=?", (body["external_ref"],)).fetchone()
                if existing:
                    c.execute("COMMIT")
                    return 200, {**dict(existing), "replay": True}
                if not c.execute("SELECT 1 FROM assets WHERE asset_no=?", (body["asset_no"],)).fetchone():
                    c.execute("COMMIT")
                    return 422, self._err("ASSET_NOT_FOUND", f"unknown asset {body['asset_no']}")
                n = c.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0] + 1
                wo_id = f"WO-{n:05d}"
                c.execute("INSERT INTO work_orders(id, external_ref, asset_no, title, description, priority, status, category,"
                          " created_at, due_at, scheduled_start, scheduled_end, correlation_id)"
                          " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (wo_id, body["external_ref"], body["asset_no"], body["title"].strip(), desc, body["priority"],
                           "open", category, created, due, body.get("scheduled_start"), body.get("scheduled_end"), correlation_id))
                row = c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone()
                c.execute("COMMIT")
                return 201, {**dict(row), "replay": False}
            except Exception:
                c.execute("ROLLBACK")
                raise

    def acknowledge(self, wo_id, when=None):
        with self._lock, connect(self.path) as c:
            row = c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone()
            if not row:
                return 404, self._err("NOT_FOUND", "work order not found")
            if row["status"] == "open":
                c.execute("UPDATE work_orders SET status='acknowledged', acknowledged_at=? WHERE id=?", (when or utc_iso(), wo_id))
            return 200, dict(c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone())

    def complete(self, wo_id, completed_at=None, labour_hours=None, material_cost=None):
        with self._lock, connect(self.path) as c:
            row = c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone()
            if not row:
                return 404, self._err("NOT_FOUND", "work order not found")
            if row["status"] == "completed":
                return 200, dict(row)
            for v in (labour_hours, material_cost):
                if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v > 1e6):
                    return 400, self._err("INVALID_COST", "labour_hours and material_cost must be non-negative numbers")
            done = completed_at or utc_iso()
            c.execute("UPDATE work_orders SET status='completed', completed_at=?, labour_hours=?, material_cost=?,"
                      " acknowledged_at=COALESCE(acknowledged_at, ?) WHERE id=?", (done, labour_hours, material_cost, done, wo_id))
            return 200, dict(c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone())

    def list_work_orders(self):
        with self._lock, connect(self.path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM work_orders ORDER BY created_at DESC, id DESC")]

    def list_assets(self):
        with self._lock, connect(self.path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM assets ORDER BY asset_no")]

    def authorised(self, headers):
        import hmac
        return hmac.compare_digest(headers.get("X-API-Key", ""), self.api_key)
