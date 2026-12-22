"""Mine operations platform demo.   python3 app.py

Starts: Ops API + dashboard (:8090), simulated ERP (:8091), a fleet simulator and the outbox retry loop.
All equipment, readings and work orders are synthetic.
"""
import random
import sys
import threading
import time
from pathlib import Path

from minops import config, export
from minops.db import connect
from minops.erp import Erp
from minops.ops import Ops
from minops.sim import Simulator
from minops.web import erp_handler, ops_handler, start

HERE = Path(__file__).resolve().parent


def seed_history(ops, erp, sim, hours=24):
    """First run only: 24h of history through the real ingest path, then sync and close old work orders."""
    now = time.time()
    sim.backfill(ops.ingest, now, hours=hours)
    ops.flush_outbox()
    rng = random.Random(7)
    for a in ops.alerts(limit=10000):
        if a["work_order_ref"] and a["closed_at"]:        # historic jobs were completed some time after opening
            erp.complete(a["work_order_ref"], _later(a["opened_at"], rng.randint(25, 95)))


def _later(iso_ts, minutes):
    from minops.ops import parse_ts
    from minops.db import utc_iso
    return utc_iso(parse_ts(iso_ts).timestamp() + minutes * 60)


def main():
    data = HERE / "data"
    data.mkdir(exist_ok=True)
    erp = Erp(str(data / "erp.db"))
    erp_srv = start(erp_handler(erp), config.ERP_PORT)
    ops = Ops(str(data / "ops.db"), f"http://127.0.0.1:{config.ERP_PORT}")
    ops_srv = start(ops_handler(ops), config.OPS_PORT)
    threading.Thread(target=erp_srv.serve_forever, daemon=True).start()
    threading.Thread(target=ops_srv.serve_forever, daemon=True).start()

    sim = Simulator()
    ops.sim = sim
    ops.on_work_order_completed = sim.clear_faults

    with connect(ops.path) as c:
        empty = c.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0] == 0
    if empty:
        print("First run: generating 24h of synthetic history ...")
        seed_history(ops, erp, sim)
    else:                                  # resume the simulation from the stored engine hours
        with connect(ops.path) as c:
            for row in c.execute("SELECT equipment_id, MAX(engine_hours) h FROM telemetry GROUP BY equipment_id"):
                sim.machines[row["equipment_id"]].hours = row["h"]

    def retry_loop():
        while True:
            time.sleep(config.OUTBOX_RETRY_S)
            try:
                ops.flush_outbox()
            except Exception:
                pass
    threading.Thread(target=retry_loop, daemon=True).start()
    threading.Thread(target=sim.run_live, args=(f"http://127.0.0.1:{config.OPS_PORT}",), daemon=True).start()

    if "--export" in sys.argv:
        print(export.write_all(ops, str(HERE / "exports")))
        return
    print(f"Dashboard + Ops API : http://127.0.0.1:{config.OPS_PORT}")
    print(f"Simulated ERP       : http://127.0.0.1:{config.ERP_PORT}   (needs X-API-Key)")
    print(f"Power BI CSV export : http://127.0.0.1:{config.OPS_PORT}/export   or  python3 app.py --export")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
