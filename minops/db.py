import contextlib
import sqlite3
from datetime import datetime, timezone

SCHEMA_VERSION = 2


def connect(path):
    c = sqlite3.connect(path, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return contextlib.closing(c)


def utc_iso(epoch=None):
    d = datetime.fromtimestamp(epoch, timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_iso_ms(epoch=None):
    d = datetime.fromtimestamp(epoch, timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def epoch_of(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


OPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equipment (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    type         TEXT NOT NULL CHECK (type IN ('haul_truck','excavator','loader','pump','water_truck','dozer')),
    site         TEXT NOT NULL,
    erp_asset_no TEXT NOT NULL,          -- how the ERP knows this machine
    temp_limit_c REAL NOT NULL,
    fuel_low_pct REAL NOT NULL,
    commissioned_on TEXT,                -- synthetic
    tank_l       REAL,                   -- fuel tank capacity, used to turn fuel % changes into litres
    payload_t    REAL                    -- nominal payload (haul trucks)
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
CREATE INDEX IF NOT EXISTS ix_tel_ts ON telemetry(ts);
-- rejected readings are append-only evidence: investigation never edits them
CREATE TABLE IF NOT EXISTS rejected (
    id           INTEGER PRIMARY KEY,
    received_at  TEXT NOT NULL,
    equipment_id TEXT,
    reason       TEXT NOT NULL,
    payload      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rej_at ON rejected(received_at);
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
    work_order_ref TEXT,
    correlation_id TEXT
);
-- at most one open alert per machine per rule
CREATE UNIQUE INDEX IF NOT EXISTS ux_alert_open ON alerts(equipment_id, rule) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_alert_eq ON alerts(equipment_id, opened_at);
-- transactional outbox: work orders still to be sent to the ERP
CREATE TABLE IF NOT EXISTS outbox (
    id              INTEGER PRIMARY KEY,
    alert_id        INTEGER NOT NULL UNIQUE REFERENCES alerts(id),
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    synced_at       TEXT,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','dead')),
    correlation_id  TEXT,
    idempotency_key TEXT,
    created_at      TEXT,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    api_ms          REAL,
    dead_at         TEXT
);
CREATE INDEX IF NOT EXISTS ix_outbox_status ON outbox(status, next_attempt_at);
CREATE TABLE IF NOT EXISTS integration_events (
    id             INTEGER PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    alert_id       INTEGER,
    step           TEXT NOT NULL,
    status         TEXT NOT NULL,           -- ok | failed | retry | info
    at             TEXT NOT NULL,
    detail         TEXT
);
CREATE INDEX IF NOT EXISTS ix_ievt_corr ON integration_events(correlation_id);
CREATE INDEX IF NOT EXISTS ix_ievt_at ON integration_events(at);
-- completed haul cycles reported by the (simulated) fleet management system
CREATE TABLE IF NOT EXISTS haul_cycles (
    id           INTEGER PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(id),
    cycle_end    TEXT NOT NULL,             -- dump time
    cycle_s      REAL NOT NULL,
    payload_t    REAL NOT NULL,
    material     TEXT NOT NULL CHECK (material IN ('ore','waste')),
    route        TEXT NOT NULL,
    received_at  TEXT NOT NULL,
    UNIQUE (equipment_id, cycle_end)
);
CREATE INDEX IF NOT EXISTS ix_cyc_end ON haul_cycles(cycle_end);
-- equipment state intervals derived from telemetry transitions
CREATE TABLE IF NOT EXISTS state_log (
    id           INTEGER PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(id),
    state        TEXT NOT NULL CHECK (state IN ('operating','idle','down','no_data')),
    started_at   TEXT NOT NULL,
    ended_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_state_open ON state_log(equipment_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_state_eq ON state_log(equipment_id, started_at);
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS health_snapshots (
    id           INTEGER PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment(id),
    ts           TEXT NOT NULL,
    score        REAL,
    details      TEXT NOT NULL,
    UNIQUE (equipment_id, ts)
);
CREATE TABLE IF NOT EXISTS dq_issues (
    id            INTEGER PRIMARY KEY,
    day           TEXT NOT NULL,
    equipment_id  TEXT NOT NULL,
    source        TEXT NOT NULL,
    rule          TEXT NOT NULL,
    severity      TEXT NOT NULL,
    detected_at   TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    occurrences   INTEGER NOT NULL DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','investigating','resolved')),
    notes         TEXT NOT NULL DEFAULT '',
    resolved_at   TEXT,
    resolved_by   TEXT,
    UNIQUE (equipment_id, rule, day)
);
"""

ERP_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    asset_no    TEXT PRIMARY KEY,
    description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_orders (
    id              TEXT PRIMARY KEY,
    external_ref    TEXT NOT NULL UNIQUE,   -- idempotency key supplied by the caller
    asset_no        TEXT NOT NULL REFERENCES assets(asset_no),
    title           TEXT NOT NULL,
    description     TEXT NOT NULL,
    priority        TEXT NOT NULL CHECK (priority IN ('low','medium','high')),
    status          TEXT NOT NULL CHECK (status IN ('open','acknowledged','completed')),
    category        TEXT NOT NULL DEFAULT 'corrective' CHECK (category IN ('corrective','planned')),
    created_at      TEXT NOT NULL,
    due_at          TEXT,
    acknowledged_at TEXT,
    completed_at    TEXT,
    labour_hours    REAL,
    material_cost   REAL,
    scheduled_start TEXT,
    scheduled_end   TEXT,
    correlation_id  TEXT
);
"""
