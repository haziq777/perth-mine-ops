import contextlib
import sqlite3
from datetime import datetime, timezone


def connect(path):
    c = sqlite3.connect(path, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    return contextlib.closing(c)


def utc_iso(epoch=None):
    d = datetime.fromtimestamp(epoch, timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


OPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    type         TEXT NOT NULL CHECK (type IN ('haul_truck','pump','loader')),
    site         TEXT NOT NULL,
    erp_asset_no TEXT NOT NULL,          -- how the ERP knows this machine
    temp_limit_c REAL NOT NULL,
    fuel_low_pct REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry (
    id           INTEGER PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(id),
    ts           TEXT NOT NULL,
    engine_temp_c REAL NOT NULL,
    fuel_pct     REAL NOT NULL,
    engine_hours REAL NOT NULL,
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    speed_kph    REAL NOT NULL,
    engine_on    INTEGER NOT NULL,
    received_at  TEXT NOT NULL,
    UNIQUE (equipment_id, ts)            -- one reading per machine per timestamp
);
CREATE INDEX IF NOT EXISTS ix_tel_eq_ts ON telemetry(equipment_id, ts);
CREATE TABLE IF NOT EXISTS rejected (
    id           INTEGER PRIMARY KEY,
    received_at  TEXT NOT NULL,
    equipment_id TEXT,
    reason       TEXT NOT NULL,
    payload      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS duplicates (
    id           INTEGER PRIMARY KEY,
    received_at  TEXT NOT NULL,
    equipment_id TEXT NOT NULL,
    ts           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id           INTEGER PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(id),
    rule         TEXT NOT NULL,
    severity     TEXT NOT NULL,
    detail       TEXT NOT NULL,
    opened_at    TEXT NOT NULL,
    closed_at    TEXT,
    telemetry_id INTEGER REFERENCES telemetry(id),
    work_order_ref TEXT
);
-- at most one open alert per machine per rule
CREATE UNIQUE INDEX IF NOT EXISTS ux_alert_open ON alerts(equipment_id, rule) WHERE closed_at IS NULL;
-- transactional outbox: work orders still to be sent to the ERP
CREATE TABLE IF NOT EXISTS outbox (
    id          INTEGER PRIMARY KEY,
    alert_id    INTEGER NOT NULL UNIQUE REFERENCES alerts(id),
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    synced_at   TEXT
);
"""

ERP_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    asset_no    TEXT PRIMARY KEY,
    description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_orders (
    id            TEXT PRIMARY KEY,
    external_ref  TEXT NOT NULL UNIQUE,   -- idempotency key supplied by the caller
    asset_no      TEXT NOT NULL REFERENCES assets(asset_no),
    title         TEXT NOT NULL,
    description   TEXT NOT NULL,
    priority      TEXT NOT NULL CHECK (priority IN ('low','medium','high')),
    status        TEXT NOT NULL CHECK (status IN ('open','completed')),
    created_at    TEXT NOT NULL,
    completed_at  TEXT
);
"""
