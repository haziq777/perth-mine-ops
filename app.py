"""Perth Mine Ops platform.   python3 app.py

Starts the Ops API + dashboard (:8090), a simulated ERP (:8091), a synthetic fleet simulator and the outbox retry loop.
All equipment, readings and work orders are synthetic; only the map geometry is real (OpenStreetMap).

Options:  --export         write the Power BI CSV files and exit
          --reset          move any existing data/ folder aside and start fresh
          --tls-cert F --tls-key F   serve the dashboard over HTTPS (needed for a hosted deployment)
          --host H         bind address for the dashboard (default 127.0.0.1; the ERP always stays on localhost)
"""
import json
import os
import random
import secrets
import ssl
import sys
import threading
import time
from pathlib import Path

from minops import config, export
from minops.db import connect, utc_iso
from minops.erp import Erp
from minops.ops import Ops, parse_ts
from minops.security import Auth, seed_demo_users
from minops.sim import Simulator
from minops.routes import extension
from minops.web import erp_handler, ops_handler, start

HERE = Path(__file__).resolve().parent
ERP_ASSET = {"HT-03": "AST-10003", "PU-01": "AST-10006", "EX-01": "AST-10009"}


def load_secrets(data):
    """Random per-install secrets, kept in a 0600 file inside data/ (excluded from git). Never sent to the browser."""
    path = data / "secrets.json"
    if path.exists():
        return json.loads(path.read_text())
    s = {"erp_key": secrets.token_urlsafe(24), "device_key": secrets.token_urlsafe(24)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(s, f)
    return s


def _later(iso_ts, minutes):
    return utc_iso(parse_ts(iso_ts).timestamp() + minutes * 60)


def seed_history(ops, erp, sim, hours=72):
    """First run only: history through the real ingest path, then ERP work-order history with costs."""
    now = time.time()
    sim.backfill(ops.ingest, now, hours=hours, ingest_cycle=ops.ingest_cycle)
    ops.flush_outbox()
    rng = random.Random(7)
    for a in sorted(ops.alerts(limit=10000), key=lambda a: a["opened_at"]):
        wo = a["work_order_ref"]
        if not wo or a["equipment_id"] == "WT-01":            # the water truck job is deliberately left open and overdue
            continue
        if a["closed_at"]:
            ack = rng.randint(8, 35)
            erp.acknowledge(wo, _later(a["opened_at"], ack))
            erp.complete(wo, _later(a["opened_at"], ack + rng.randint(25, 120)),
                         round(rng.uniform(1.5, 6.0), 1), round(rng.uniform(250, 2800), 0))
    # planned maintenance: scheduled in the ERP, matching the windows in which the simulator parked the machines
    for eid, kind, a, b in sim.default_plan(now):
        if kind != "maintenance":
            continue
        status, wo = erp.create_work_order({
            "external_ref": f"PLAN-{eid}-{int(a)}", "asset_no": ERP_ASSET[eid], "title": f"Scheduled service: {eid}",
            "priority": "low", "category": "planned", "requested_at": utc_iso(a - 7 * 86400),
            "scheduled_start": utc_iso(a), "scheduled_end": utc_iso(b)})
        erp.complete(wo["id"], utc_iso(b), round((b - a) / 3600 * 2, 1), round(rng.uniform(900, 2200), 0))
    erp.create_work_order({                                    # an upcoming service, still open
        "external_ref": f"PLAN-EX-01-{int(now)}", "asset_no": ERP_ASSET["EX-01"], "title": "Scheduled service: EX-01",
        "priority": "low", "category": "planned", "requested_at": utc_iso(now - 86400),
        "scheduled_start": utc_iso(now + 2 * 86400), "scheduled_end": utc_iso(now + 2 * 86400 + 4 * 3600)})


def main():
    argv = sys.argv[1:]

    def opt(name):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None

    data = HERE / "data"
    if "--reset" in argv and data.exists():
        data.rename(HERE / f"data.old-{int(time.time())}")
    data.mkdir(exist_ok=True)
    sec = load_secrets(data)
    try:
        Ops(str(data / "ops.db"), "http://127.0.0.1:1", sec["erp_key"], auto_flush=False)
    except RuntimeError as e:                                  # database from an older schema: it is only synthetic data
        print(e, "\nMoving it aside and starting fresh.")
        data.rename(HERE / f"data.old-{int(time.time())}")
        data.mkdir()
        sec = load_secrets(data)

    tls = bool(opt("--tls-cert") and opt("--tls-key"))
    host = opt("--host") or "127.0.0.1"
    scheme = "https" if tls else "http"
    erp = Erp(str(data / "erp.db"), sec["erp_key"])
    erp_srv = start(erp_handler(erp), config.ERP_PORT)
    ops = Ops(str(data / "ops.db"), f"http://127.0.0.1:{config.ERP_PORT}", sec["erp_key"])
    auth = Auth(str(data / "auth.db"), secure_cookies=tls)
    ops.auth = auth
    ops_srv = start(ops_handler(ops, auth, sec["device_key"], extensions=(extension,)), config.OPS_PORT, host)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(opt("--tls-cert"), opt("--tls-key"))
        ops_srv.socket = ctx.wrap_socket(ops_srv.socket, server_side=True)
    threading.Thread(target=erp_srv.serve_forever, daemon=True).start()
    threading.Thread(target=ops_srv.serve_forever, daemon=True).start()

    new_users = seed_demo_users(auth, str(data / "demo-accounts.txt"))

    sim = Simulator()
    ops.sim = sim
    ops.on_work_order_completed = sim.clear_faults
    with connect(ops.path) as c:
        empty = c.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0] == 0
    if empty:
        print("First run: generating 72h of synthetic history (this takes a little while) ...")
        seed_history(ops, erp, sim)
    else:                                                      # resume the simulation from the stored engine hours
        with connect(ops.path) as c:
            for row in c.execute("SELECT t.equipment_id, t.engine_hours h, t.fuel_pct f, t.engine_temp_c temp FROM telemetry t "
                                 "JOIN (SELECT equipment_id, MAX(ts) ts FROM telemetry GROUP BY equipment_id) m "
                                 "ON m.equipment_id = t.equipment_id AND m.ts = t.ts"):
                mach = sim.machines.get(row["equipment_id"])
                if mach:                                       # continue from the last stored state so restarts leave no jump in the data
                    mach.hours, mach.fuel, mach.temp = row["h"], row["f"], row["temp"]

    def retry_loop():
        while True:
            time.sleep(config.OUTBOX_RETRY_S)
            try:
                ops.flush_outbox(respect_backoff=True)
            except Exception as e:
                print("retry loop error:", type(e).__name__)
    threading.Thread(target=retry_loop, daemon=True).start()
    threading.Thread(target=sim.run_live, args=(f"{scheme}://127.0.0.1:{config.OPS_PORT}", 3.0, None, sec["device_key"]),
                     daemon=True).start()

    if "--export" in argv:
        print(export.write_all(ops, str(HERE / "exports")))
        return
    print(f"Dashboard + Ops API : {scheme}://127.0.0.1:{config.OPS_PORT}")
    print(f"Simulated ERP       : http://127.0.0.1:{config.ERP_PORT}   (needs its API key; localhost only)")
    if new_users:
        print(f"Demo accounts       : created. Passwords are in {data / 'demo-accounts.txt'} (readable only by you)")
    else:
        print("Sign in with an account from data/demo-accounts.txt")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
