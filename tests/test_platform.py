import csv
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops import config, export  # noqa: E402
from minops.db import utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops  # noqa: E402
from minops.web import erp_handler, ops_handler, start  # noqa: E402

T0 = time.time()


def reading(eid="HT-01", at=0, **over):
    r = {"equipment_id": eid, "ts": utc_iso(T0 - 600 + at), "engine_temp_c": 85.0, "fuel_pct": 60.0,
         "engine_hours": 5000.0 + at / 3600, "lat": -22.9, "lon": 118.6, "speed_kph": 30.0, "engine_on": True}
    r.update(over)
    return r


def http(method, url, body=None, headers=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Platform(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.erp = Erp(os.path.join(self.tmp.name, "erp.db"))
        self.erp_srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.erp_srv.serve_forever, daemon=True).start()
        self.erp_url = f"http://127.0.0.1:{self.erp_srv.server_port}"
        self.ops = Ops(os.path.join(self.tmp.name, "ops.db"), self.erp_url, auto_flush=False)
        self.ops_srv = start(ops_handler(self.ops), 0)
        threading.Thread(target=self.ops_srv.serve_forever, daemon=True).start()
        self.ops_url = f"http://127.0.0.1:{self.ops_srv.server_port}"

    def tearDown(self):
        for s in (self.erp_srv, self.ops_srv):
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def stock(self, eid="HT-01"):
        return [f for f in self.ops.fleet() if f["id"] == eid][0]

    # ---- ingestion ------------------------------------------------------------------
    def test_valid_reading_is_stored_over_http(self):
        status, body = http("POST", self.ops_url + "/telemetry", reading())
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(body)["status"], "accepted")
        self.assertEqual(self.ops.stats()["readings"], 1)

    def test_bad_data_is_rejected_and_logged(self):
        cases = {
            "temp out of range": reading(engine_temp_c=999),
            "missing field": {k: v for k, v in reading().items() if k != "fuel_pct"},
            "nan": reading(engine_temp_c=float("nan")),
            "string number": reading(fuel_pct="60"),
            "bool as number": reading(speed_kph=True),
            "no timezone": reading(ts="2026-01-01T10:00:00"),
            "future": reading(ts=utc_iso(time.time() + 7200)),
            "speed with engine off": reading(engine_on=False, speed_kph=20.0),
            "outside australia": reading(lat=40.0),
        }
        for label, payload in cases.items():
            with self.subTest(label):
                self.assertEqual(self.ops.ingest(payload)[0], 400)
        self.assertEqual(self.ops.ingest(reading("HT-99"))[0], 404)
        self.assertEqual(self.ops.stats()["readings"], 0)
        self.assertEqual(self.ops.stats()["rejected"], len(cases) + 1)

    def test_duplicates_are_ignored_not_stored_twice(self):
        self.assertEqual(self.ops.ingest(reading())[0], 201)
        status, body = self.ops.ingest(reading())
        self.assertEqual((status, body["status"]), (200, "duplicate"))
        s = self.ops.stats()
        self.assertEqual((s["readings"], s["duplicates"]), (1, 1))

    def test_same_timestamp_different_values_is_a_conflict(self):
        self.ops.ingest(reading())
        self.assertEqual(self.ops.ingest(reading(engine_temp_c=90.0))[0], 409)
        self.assertEqual(self.ops.stats()["readings"], 1)

    def test_engine_hours_cannot_go_backwards(self):
        self.ops.ingest(reading(at=0, engine_hours=5000.0))
        status, _ = self.ops.ingest(reading(at=60, engine_hours=4990.0))
        self.assertEqual(status, 400)

    def test_concurrent_duplicates_store_one_row(self):
        results = []
        ts = [threading.Thread(target=lambda: results.append(self.ops.ingest(reading())[0])) for _ in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(results), [200] * 19 + [201])
        self.assertEqual(self.ops.stats()["readings"], 1)

    # ---- rules ----------------------------------------------------------------------------
    def test_overheat_opens_one_alert_and_one_work_order(self):
        for i in range(3):    # three hot readings must still produce a single alert
            self.ops.ingest(reading(at=i * 10, engine_temp_c=118.0))
        alerts = self.ops.alerts(open_only=True)
        self.assertEqual([a["rule"] for a in alerts], ["ENGINE_TEMP_HIGH"])
        self.assertEqual(self.ops.flush_outbox(), 1)
        wos = self.erp.list_work_orders()
        self.assertEqual(len(wos), 1)
        self.assertEqual((wos[0]["asset_no"], wos[0]["priority"]), ("AST-10001", "high"))   # HT-01 mapped to ERP asset

    def test_alert_closes_with_hysteresis(self):
        self.ops.ingest(reading(at=0, engine_temp_c=118.0))
        self.ops.ingest(reading(at=10, engine_temp_c=103.0))      # below limit but inside the 5 C band
        self.assertEqual(len(self.ops.alerts(open_only=True)), 1)
        self.ops.ingest(reading(at=20, engine_temp_c=95.0))
        self.assertEqual(len(self.ops.alerts(open_only=True)), 0)

    def test_low_fuel_alert_and_recovery(self):
        self.ops.ingest(reading(at=0, fuel_pct=9.0))
        self.assertEqual(self.ops.alerts(open_only=True)[0]["rule"], "LOW_FUEL")
        self.ops.ingest(reading(at=10, fuel_pct=22.0))            # above threshold but not by the margin
        self.assertEqual(len(self.ops.alerts(open_only=True)), 1)
        self.ops.ingest(reading(at=20, fuel_pct=90.0))
        self.assertEqual(len(self.ops.alerts(open_only=True)), 0)

    def test_idle_alert_needs_sustained_idling_and_creates_no_work_order(self):
        for i in range(0, 120, 20):                               # 100 s idle: not long enough
            self.ops.ingest(reading(at=i, speed_kph=0.0))
        self.assertEqual(len(self.ops.alerts(open_only=True)), 0)
        for i in range(120, 260, 20):                             # now > 3 min
            self.ops.ingest(reading(at=i, speed_kph=0.0))
        self.assertEqual([a["rule"] for a in self.ops.alerts(open_only=True)], ["EXCESS_IDLE"])
        self.assertEqual(self.ops.flush_outbox(), 0)
        self.ops.ingest(reading(at=300, speed_kph=25.0))          # truck moves again
        self.assertEqual(len(self.ops.alerts(open_only=True)), 0)

    def test_pumps_never_raise_idle_alerts(self):
        for i in range(0, 400, 20):
            self.ops.ingest(reading("PU-01", at=i, speed_kph=0.0))
        self.assertEqual(self.ops.alerts(), [])

    def test_late_reading_is_stored_but_does_not_change_alert_state(self):
        self.ops.ingest(reading(at=100, engine_temp_c=80.0))
        self.ops.ingest(reading(at=50, engine_temp_c=130.0))      # arrives late, older than the latest
        self.assertEqual(self.ops.stats()["readings"], 2)
        self.assertEqual(self.ops.alerts(), [])

    # ---- ERP integration ----------------------------------------------------------------------
    def test_erp_rejects_calls_without_api_key(self):
        self.assertEqual(http("GET", self.erp_url + "/work-orders")[0], 401)
        self.assertEqual(http("GET", self.erp_url + "/work-orders", headers={"X-API-Key": config.ERP_API_KEY})[0], 200)

    def test_erp_work_order_creation_is_idempotent_and_validates_asset(self):
        body = {"external_ref": "X-1", "asset_no": "AST-10001", "title": "t", "priority": "low"}
        self.assertEqual(self.erp.create_work_order(body)[0], 201)
        status, again = self.erp.create_work_order(body)
        self.assertEqual((status, again["replay"]), (200, True))
        self.assertEqual(len(self.erp.list_work_orders()), 1)
        self.assertEqual(self.erp.create_work_order({**body, "external_ref": "X-2", "asset_no": "AST-99999"})[0], 422)

    def test_outbox_flush_twice_does_not_duplicate_work_orders(self):
        self.ops.ingest(reading(engine_temp_c=120.0))
        self.assertEqual(self.ops.flush_outbox(), 1)
        self.assertEqual(self.ops.flush_outbox(), 0)
        self.assertEqual(len(self.erp.list_work_orders()), 1)

    def test_erp_outage_keeps_work_order_queued_then_delivers(self):
        down = Ops(os.path.join(self.tmp.name, "ops2.db"), "http://127.0.0.1:1", auto_flush=False)  # nothing listens
        down.ingest(reading(engine_temp_c=120.0))
        self.assertEqual(down.flush_outbox(), 0)
        self.assertEqual(down.stats()["pending_sync"], 1)         # not lost
        down.erp_url = self.erp_url                               # ERP comes back
        self.assertEqual(down.flush_outbox(), 1)
        self.assertEqual(down.stats()["pending_sync"], 0)
        self.assertEqual(len(self.erp.list_work_orders()), 1)
        self.assertTrue(down.alerts()[0]["work_order_ref"].startswith("WO-"))

    def test_completing_work_order_triggers_recovery_hook(self):
        called = []
        self.ops.on_work_order_completed = called.append
        self.ops.ingest(reading(engine_temp_c=120.0))
        self.ops.flush_outbox()
        wo = self.erp.list_work_orders()[0]["id"]
        self.assertEqual(self.ops.complete_work_order(wo)[0], 200)
        self.assertEqual(called, ["HT-01"])

    # ---- exports ------------------------------------------------------------------------------------
    def test_star_schema_facts_only_reference_existing_dimension_keys(self):
        self.ops.ingest(reading(at=0))
        self.ops.ingest(reading("HT-02", at=0, engine_temp_c=120.0))
        self.ops.ingest(reading("HT-03", at=0, fuel_pct=5.0))
        self.ops.ingest(reading(engine_temp_c=999))               # rejected -> data quality fact
        self.ops.flush_outbox()
        t = export.build(self.ops)
        keys = {"equipment_key": {r[0] for r in t["dim_equipment"][1]},
                "date_key": {r[0] for r in t["dim_date"][1]},
                "rule_key": {r[0] for r in t["dim_rule"][1]}}
        for fact in ("fact_telemetry", "fact_alert", "fact_work_order", "fact_rejected_reading"):
            cols, rows = t[fact]
            self.assertTrue(rows, fact)
            for col, valid in [("equipment_key", keys["equipment_key"]), ("date_key", keys["date_key"]),
                               ("opened_date_key", keys["date_key"]), ("created_date_key", keys["date_key"]),
                               ("rule_key", keys["rule_key"])]:
                if col in cols:
                    i = cols.index(col)
                    for row in rows:
                        if row[i] is not None:
                            self.assertIn(row[i], valid, f"{fact}.{col}")
        wo_cols, wo_rows = t["fact_work_order"]
        self.assertTrue(all(r[wo_cols.index("alert_id")] is not None for r in wo_rows))   # every WO traces to an alert

    def test_history_endpoint_returns_recent_readings_in_order(self):
        for i in range(5):
            self.ops.ingest(reading(at=i * 10))
        status, raw = http("GET", self.ops_url + "/api/history?equipment_id=HT-01&minutes=30")
        body = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["readings"]), 5)
        self.assertEqual([r["ts"] for r in body["readings"]], sorted(r["ts"] for r in body["readings"]))
        self.assertEqual(http("GET", self.ops_url + "/api/history?equipment_id=HT-01&minutes=abc")[0], 400)
        self.assertEqual(json.loads(http("GET", self.ops_url + "/api/history?equipment_id=PU-01")[1])["readings"], [])

    def test_site_geometry_and_static_assets_are_served(self):
        for path in ("/site.json", "/vendor/leaflet.js", "/vendor/leaflet.css", "/app.js", "/"):
            self.assertEqual(http("GET", self.ops_url + path)[0], 200, path)
        self.assertEqual(http("GET", self.ops_url + "/../app.py")[0], 404)

    def test_csv_endpoint_parses_and_matches_row_count(self):
        self.ops.ingest(reading(at=0))
        self.ops.ingest(reading(at=10))
        status, raw = http("GET", self.ops_url + "/export/fact_telemetry.csv")
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(raw.decode())))
        self.assertEqual(len(rows) - 1, 2)
        self.assertEqual(rows[0][0], "telemetry_id")
        self.assertEqual(http("GET", self.ops_url + "/export/nope.csv")[0], 404)


if __name__ == "__main__":
    unittest.main()
