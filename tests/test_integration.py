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
from minops import config  # noqa: E402
from minops.db import connect, utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops  # noqa: E402
from minops.web import erp_handler, start  # noqa: E402


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


def hot(t, eid="HT-01"):
    return {"equipment_id": eid, "ts": utc_iso(t), "engine_temp_c": 125.0, "fuel_pct": 60.0, "engine_hours": 5000.0,
            "lat": -22.9, "lon": 118.6, "speed_kph": 20.0, "engine_on": True}


class Integration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.erp = Erp(os.path.join(self.tmp.name, "erp.db"), "k")
        self.srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        self.ops = Ops(os.path.join(self.tmp.name, "ops.db"), self.url, "k", clock=self.clock, auto_flush=False)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def trigger(self, eid="HT-01"):
        st, resp = self.ops.ingest(hot(self.clock.t - 1, eid))
        self.assertEqual(st, 201)
        return self.ops._rows("SELECT * FROM outbox ORDER BY id DESC LIMIT 1")[0]

    def outbox(self):
        return self.ops._rows("SELECT * FROM outbox ORDER BY id")

    def steps(self, corr):
        return [e["step"] for e in self.ops.integration_events(corr)]

    # --- the scenario the brief singles out ---------------------------------------------------
    def test_lost_response_does_not_create_a_second_work_order(self):
        ob = self.trigger()
        self.erp.chaos["drop_responses"] = 1                    # ERP processes the request, the answer never arrives
        self.assertEqual(self.ops.flush_outbox(), 0)
        self.assertEqual(len(self.erp.list_work_orders()), 1)  # the work order exists in the ERP...
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("pending", 1))   # ...but Ops does not know, so it stays queued
        self.assertIn("lost", row["last_error"])
        self.erp.chaos["drop_responses"] = 0
        self.clock.t += 3600
        self.assertEqual(self.ops.flush_outbox(respect_backoff=True), 1)
        self.assertEqual(len(self.erp.list_work_orders()), 1)  # the retry returned the original, no duplicate
        self.assertEqual(self.outbox()[0]["status"], "sent")
        alert = self.ops.alerts()[0]
        self.assertEqual(alert["work_order_ref"], self.erp.list_work_orders()[0]["id"])
        steps = self.steps(ob["correlation_id"])
        self.assertIn("erp_request_failed", steps)
        details = " ".join(e["detail"] for e in self.ops.integration_events(ob["correlation_id"]))
        self.assertIn("duplicate request ignored", details)
        self.assertTrue(self.ops.reconcile()["reconciled"])

    def test_outage_recovery_and_exponential_backoff(self):
        self.trigger()
        self.erp.chaos["down"] = True
        delays = []
        for _ in range(4):
            self.ops.flush_outbox()
            row = self.outbox()[0]
            delays.append(round(row["next_attempt_at"] - self.clock.t))
            self.clock.t = row["next_attempt_at"] + 0.1
        self.assertEqual(delays, [2, 4, 8, 16])
        self.assertEqual(self.outbox()[0]["status"], "pending")
        self.assertEqual(self.ops.integration_summary()["erp_status"], "degraded")
        # backoff is respected by the background loop
        self.ops.flush_outbox()
        self.assertEqual(self.ops.flush_outbox(respect_backoff=True), 0)
        self.erp.chaos["down"] = False
        self.clock.t += 600
        self.assertEqual(self.ops.flush_outbox(respect_backoff=True), 1)
        self.assertEqual(self.ops.integration_summary()["erp_status"], "online")
        self.assertEqual(len(self.erp.list_work_orders()), 1)

    def test_backoff_is_capped(self):
        self.assertEqual(min(config.OUTBOX_BACKOFF_MAX_S, config.OUTBOX_BACKOFF_BASE_S * 2 ** 20), config.OUTBOX_BACKOFF_MAX_S)

    def test_dead_letter_after_bounded_retries_then_controlled_replay(self):
        ob = self.trigger()
        self.erp.chaos["down"] = True
        for _ in range(config.OUTBOX_MAX_ATTEMPTS):
            self.ops.flush_outbox()
            self.clock.t += 1000
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("dead", config.OUTBOX_MAX_ATTEMPTS))
        self.assertIsNotNone(row["dead_at"])
        self.assertEqual(self.ops.flush_outbox(), 0)                        # dead letters are not retried automatically
        self.assertEqual(self.ops.integration_summary()["dead"], 1)
        with self.assertRaises(ValueError):                                  # only dead-lettered events can be replayed
            self.ops.replay_dead_letter(self._pending_id())
        self.erp.chaos["down"] = False
        self.ops.replay_dead_letter(row["id"], "data.engineer")
        self.assertEqual(self.outbox()[0]["status"], "sent")
        self.assertEqual(len(self.erp.list_work_orders()), 2)               # the replayed job plus the other pending one, no duplicates
        self.assertEqual(len({w["external_ref"] for w in self.erp.list_work_orders()}), 2)
        self.assertIn("replay_requested", self.steps(ob["correlation_id"]))
        with self.assertRaises(LookupError):
            self.ops.replay_dead_letter(9999)

    def _pending_id(self):
        self.ops.ingest(hot(self.clock.t - 1, "HT-02"))
        return self.ops._rows("SELECT id FROM outbox WHERE status='pending'")[0]["id"]

    def test_non_retryable_error_goes_straight_to_dead_letter_and_raises_dq_issue(self):
        with connect(self.ops.path) as c:
            c.execute("UPDATE equipment SET erp_asset_no='AST-99999' WHERE id='HT-01'")
        self.trigger()
        self.ops.flush_outbox()
        row = self.outbox()[0]
        self.assertEqual((row["status"], row["attempts"]), ("dead", 1))
        self.assertIn("ASSET_NOT_FOUND", row["last_error"])
        self.assertTrue(any(i["rule"] == "ERP_MAPPING_FAILED" for i in self.ops._rows("SELECT * FROM dq_issues")))

    def test_every_request_carries_correlation_and_idempotency_ids(self):
        ob = self.trigger()
        self.ops.flush_outbox()
        wo = self.erp.list_work_orders()[0]
        self.assertEqual(wo["external_ref"], ob["idempotency_key"])
        self.assertEqual(wo["correlation_id"], ob["correlation_id"])
        steps = self.steps(ob["correlation_id"])
        want = ["telemetry_received", "data_validated", "rule_triggered", "alert_created", "erp_asset_mapped", "outbox_event_created",
                "erp_request_submitted", "work_order_confirmed", "analytics_updated"]
        self.assertEqual([s for s in steps if s in want], want)

    def test_reconciliation_detects_missing_and_orphans(self):
        self.trigger()
        self.erp.chaos["down"] = True
        self.ops.flush_outbox()
        self.erp.chaos["down"] = False
        r = self.ops.reconcile()
        self.assertEqual((r["expected"], r["matched"], len(r["missing_in_erp"]), r["reconciled"]), (1, 0, 1, False))
        self.clock.t += 600
        self.ops.flush_outbox()
        self.erp.create_work_order({"external_ref": "MANUAL-1", "asset_no": "AST-10002", "title": "typed in by hand", "priority": "low"})
        r = self.ops.reconcile()
        self.assertEqual((r["matched"], len(r["orphans_in_erp"])), (1, 1))
        self.assertFalse(r["reconciled"])

    def test_erp_api_versioning_and_structured_errors(self):
        def call(path, key="k", body=None):
            req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"X-API-Key": key, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        self.assertEqual(call("/v1/work-orders")[0], 200)
        self.assertEqual(call("/work-orders")[0], 200)                      # un-versioned path kept for compatibility
        st, body = call("/v1/work-orders", key="bad")
        self.assertEqual(st, 401)
        self.assertEqual(body["error"]["code"], "unauthorised")
        st, body = call("/v1/work-orders", body={"external_ref": "r", "asset_no": "AST-10001", "title": "t", "priority": "urgent"})
        self.assertEqual((st, body["error"]["code"]), (400, "INVALID_PRIORITY"))
        st, body = call("/v1/work-orders", body={"external_ref": "r", "asset_no": "AST-1", "title": "t", "priority": "low"})
        self.assertEqual((st, body["error"]["code"]), (422, "ASSET_NOT_FOUND"))
        self.assertEqual(call("/v1/nope")[0], 404)

    def test_acknowledge_and_complete_with_costs(self):
        self.trigger()
        self.ops.flush_outbox()
        wo = self.erp.list_work_orders()[0]["id"]
        self.assertEqual(self.ops.acknowledge_work_order(wo)[0], 200)
        st, resp = self.ops.complete_work_order(wo, 3.5, 420.0)
        self.assertEqual((st, resp["labour_hours"], resp["material_cost"], resp["status"]), (200, 3.5, 420.0, "completed"))
        self.assertIsNotNone(resp["acknowledged_at"])
        self.assertEqual(self.ops.complete_work_order(wo, 9, 9)[1]["labour_hours"], 3.5)    # completing twice does not change the record
        self.assertEqual(self.ops.complete_work_order(wo, -1, 0)[0], 200)
        wo2 = self._second()
        self.assertEqual(self.ops.complete_work_order(wo2, -1, 0)[0], 400)

    def _second(self):
        self.trigger("HT-02")
        self.ops.flush_outbox()
        return [w for w in self.erp.list_work_orders() if w["status"] != "completed"][0]["id"]


if __name__ == "__main__":
    unittest.main()
