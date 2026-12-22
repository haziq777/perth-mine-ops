"""Simulated ERP / maintenance system (think SAP PM or Maximo). Separate service, own database.

The ERP knows machines by *asset number*, not by the telemetry system's equipment id.
Work orders are created idempotently using the caller's `external_ref`.
"""
import threading

from . import config
from .db import ERP_SCHEMA, connect, utc_iso

ASSETS = {f"AST-{10001 + i}": d for i, d in enumerate([
    "Haul truck 01", "Haul truck 02", "Haul truck 03", "Haul truck 04", "Haul truck 05",
    "Dewatering pump 01", "Dewatering pump 02", "Wheel loader 01"])}
PRIORITIES = {"low", "medium", "high"}


class Erp:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        with connect(self.path) as c:
            c.executescript(ERP_SCHEMA)
            c.executemany("INSERT OR IGNORE INTO assets VALUES (?,?)", ASSETS.items())

    def create_work_order(self, body):
        """Returns (http_status, body). 201 created, 200 already existed, 400/422 rejected."""
        if not isinstance(body, dict):
            return 400, {"error": "body must be a JSON object"}
        for f in ("external_ref", "asset_no", "title", "priority"):
            if not isinstance(body.get(f), str) or not body[f].strip():
                return 400, {"error": f"{f} is required"}
        if body["priority"] not in PRIORITIES:
            return 400, {"error": "priority must be low, medium or high"}
        desc = body.get("description") if isinstance(body.get("description"), str) else ""
        created = body.get("requested_at") if isinstance(body.get("requested_at"), str) else utc_iso()
        with self._lock, connect(self.path) as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                existing = c.execute("SELECT * FROM work_orders WHERE external_ref=?", (body["external_ref"],)).fetchone()
                if existing:
                    c.execute("COMMIT")
                    return 200, {**dict(existing), "replay": True}
                if not c.execute("SELECT 1 FROM assets WHERE asset_no=?", (body["asset_no"],)).fetchone():
                    c.execute("COMMIT")
                    return 422, {"error": f"unknown asset {body['asset_no']}"}
                n = c.execute("SELECT COUNT(*) FROM work_orders").fetchone()[0] + 1
                wo_id = f"WO-{n:05d}"
                c.execute("INSERT INTO work_orders VALUES (?,?,?,?,?,?,?,?,NULL)",
                          (wo_id, body["external_ref"], body["asset_no"], body["title"].strip(), desc,
                           body["priority"], "open", created))
                row = c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone()
                c.execute("COMMIT")
                return 201, {**dict(row), "replay": False}
            except Exception:
                c.execute("ROLLBACK")
                raise

    def complete(self, wo_id, completed_at=None):
        with self._lock, connect(self.path) as c:
            row = c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone()
            if not row:
                return 404, {"error": "work order not found"}
            if row["status"] == "completed":
                return 200, dict(row)
            c.execute("UPDATE work_orders SET status='completed', completed_at=? WHERE id=?",
                      (completed_at or utc_iso(), wo_id))
            return 200, dict(c.execute("SELECT * FROM work_orders WHERE id=?", (wo_id,)).fetchone())

    def list_work_orders(self):
        with self._lock, connect(self.path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM work_orders ORDER BY created_at DESC, id DESC")]

    def list_assets(self):
        with self._lock, connect(self.path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM assets ORDER BY asset_no")]

    @staticmethod
    def authorised(headers):
        return headers.get("X-API-Key") == config.ERP_API_KEY
