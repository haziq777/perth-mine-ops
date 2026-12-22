import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops import copilot, scenarios, security  # noqa: E402
from minops.db import utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops  # noqa: E402
from minops.web import erp_handler, start  # noqa: E402


def ev(res, title):
    return next(s for s in res["steps"] if s["title"] == title)["evidence"]


class ScenarioTests(unittest.TestCase):
    def test_overheating_story_is_driven_by_real_records(self):
        r = scenarios.run("overheating")
        self.assertEqual(ev(r, "Fault injected")["alert"]["rule"], "ENGINE_TEMP_HIGH")
        w = ev(r, "Work order created in the ERP")
        self.assertTrue(w["work_order"].startswith("WO-"))
        self.assertIn("work_order_confirmed", w["timeline"])
        self.assertFalse(ev(r, "Protective shutdown")["engine_on"])
        done = ev(r, "Repaired and recovered")
        self.assertEqual((done["work_order_status"], done["alert_closed"], done["engine_on"]), ("completed", True, True))

    def test_erp_outage_has_no_duplicates_and_reconciles(self):
        r = scenarios.run("erp_outage")
        self.assertEqual(ev(r, "ERP goes down")["erp_status"], "degraded")
        self.assertEqual(ev(r, "Retries back off")["retry_delays_s"], [4, 8, 16])
        lost = ev(r, "Lost response")
        self.assertEqual((lost["erp_work_orders"], lost["outbox_status"]), (1, "pending"))
        fin = ev(r, "Safe retry, no duplicate")
        self.assertEqual((fin["erp_work_orders"], fin["outbox_status"], fin["reconciled"]), (1, "sent", True))

    def test_data_quality_rejects_without_touching_accepted_history(self):
        r = scenarios.run("data_quality")
        b = ev(r, "Bad data arrives")
        self.assertEqual(b["rejected"], 5)
        self.assertEqual(b["accepted_before"], b["accepted_after"])
        self.assertTrue(ev(r, "Resolution recorded")["source_unchanged"])

    def test_underperformance_separates_estimate_from_cost(self):
        r = scenarios.run("underperformance")
        self.assertLess(ev(r, "Two trucks stop")["change_pct"], -20)
        e = ev(r, "Exposure, not loss")
        self.assertEqual(e["basis"], "estimated")
        self.assertIn("not confirmed lost revenue", e["caveat"])
        self.assertGreater(e["deferred_tonnes"], 0)

    def test_handover_spans_overnight_window(self):
        r = scenarios.run("handover")
        self.assertIn("night", ev(r, "Shift so far")["shift"])
        self.assertIn("18:00", ev(r, "Report generated")["overnight_window"])
        self.assertTrue(ev(r, "Open items")["open_work_orders"])

    def test_scenarios_cannot_touch_the_live_database(self):
        with tempfile.TemporaryDirectory() as d:
            erp = Erp(os.path.join(d, "erp.db"), "k")
            srv = start(erp_handler(erp), 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                live = Ops(os.path.join(d, "ops.db"), f"http://127.0.0.1:{srv.server_port}", "k", auto_flush=False)
                before = (live.stats(), len(erp.list_work_orders()))
                for name in scenarios.RUNNERS:
                    scenarios.run(name)
                self.assertEqual((live.stats(), len(erp.list_work_orders())), before)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_sandbox_directories_are_removed_after_a_run(self):
        lab = scenarios.Lab()
        path = lab.tmp.name
        lab.close()
        self.assertFalse(os.path.exists(path))

    def test_unknown_scenario(self):
        with self.assertRaises(KeyError):
            scenarios.run("launch_missiles")


class CopilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.erp = Erp(os.path.join(self.tmp.name, "erp.db"), "k")
        self.srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.ops = Ops(os.path.join(self.tmp.name, "ops.db"), f"http://127.0.0.1:{self.srv.server_port}", "k", auto_flush=False)
        t = self.ops.clock() - 600
        for i in range(10):
            self.ops.ingest({"equipment_id": "HT-04", "ts": utc_iso(t + i * 30), "engine_temp_c": 120.0, "fuel_pct": 60.0,
                             "engine_hours": 5000.0 + i / 100, "lat": -22.9, "lon": 118.6, "speed_kph": 20.0, "engine_on": True})
        self.ops.flush_outbox()
        self.admin = security.LEGACY_OPEN
        self.exec = security.Principal(1, "e", "e", "executive", frozenset(security.ROLES["executive"][1]))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def test_answers_cite_records_and_separate_estimates(self):
        a = copilot.ask(self.ops, self.admin, "Why did HT-04 raise an alert?")
        self.assertEqual(a["intent"], "why")
        self.assertIn({"type": "alert", "id": 1}, a["citations"])
        self.assertTrue(any("does not establish the physical cause" in n for n in a["notes"]))
        c = copilot.ask(self.ops, self.admin, "what are the costs today")
        self.assertEqual(c["intent"], "finance")
        self.assertTrue(all(e["basis"] == "estimated" for e in c["estimates"]))
        self.assertTrue(all(f["source"] for f in c["facts"]))

    def test_refuses_commands_and_sql(self):
        for q in ("stop HT-04", "please restart the ERP", "delete all alerts", "select * from users", "close the alert for HT-04; drop table alerts"):
            a = copilot.ask(self.ops, self.admin, q)
            self.assertTrue(a["refused"], q)
            self.assertEqual(a["intent"], "refused")
        self.assertEqual(len(self.ops.alerts()), 1)                      # nothing changed

    def test_respects_role_permissions(self):
        self.assertTrue(copilot.ask(self.ops, self.exec, "ERP integration status")["refused"])
        self.assertFalse(copilot.ask(self.ops, self.exec, "what are the costs today")["refused"])
        denied = copilot.ask(self.ops, self.exec, "How is data quality?")
        self.assertEqual((denied["refused"], denied["intent"]), (True, "denied"))

    def test_unknown_question_gets_examples_not_a_guess(self):
        a = copilot.ask(self.ops, self.admin, "what is the meaning of life")
        self.assertEqual(a["intent"], "help")
        self.assertTrue(a["notes"])
        self.assertTrue(copilot.ask(self.ops, self.admin, "")["intent"] == "help")

    def test_equipment_and_period_parsing(self):
        a = copilot.ask(self.ops, self.admin, "availability of ht 04 this week")
        self.assertIn("HT-04", a["answer"])
        self.assertIn("168", a["answer"])
        self.assertIn("don't know equipment", copilot.ask(self.ops, self.admin, "health of HT-77")["answer"])


if __name__ == "__main__":
    unittest.main()
