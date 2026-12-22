import csv
import io
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops import analytics as A, dq, finance  # noqa: E402
from minops.db import connect, utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops  # noqa: E402
from minops.web import erp_handler, start  # noqa: E402

AWST = A.AWST
NOW = datetime(2026, 3, 10, 5, 0, tzinfo=AWST).timestamp()      # 05:00 AWST, inside the night shift that began on 9 March


def awst(y, mo, d, h, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=AWST).timestamp()


def reading(eid, t, **over):
    r = {"equipment_id": eid, "ts": utc_iso(t), "engine_temp_c": 85.0, "fuel_pct": 60.0, "engine_hours": 5000 + t / 3600 % 1000,
         "lat": -22.9, "lon": 118.6, "speed_kph": 30.0, "engine_on": True}
    r.update(over)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.erp = Erp(os.path.join(self.tmp.name, "erp.db"), "k")
        self.srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.ops = Ops(os.path.join(self.tmp.name, "ops.db"), f"http://127.0.0.1:{self.srv.server_port}", "k",
                       clock=lambda: NOW, auto_flush=False)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def cycle(self, eid, t, payload=200.0, material="ore"):
        st, _ = self.ops.ingest_cycle({"equipment_id": eid, "cycle_end": utc_iso(t), "cycle_s": 900, "payload_t": payload,
                                       "material": material, "route": "HAUL-A"})
        self.assertIn(st, (200, 201))


class ShiftTests(unittest.TestCase):
    def test_shift_boundaries_including_midnight(self):
        cases = [((2026, 3, 10, 5, 59, 59), (date(2026, 3, 9), "night")), ((2026, 3, 10, 6, 0, 0), (date(2026, 3, 10), "day")),
                 ((2026, 3, 10, 17, 59, 59), (date(2026, 3, 10), "day")), ((2026, 3, 10, 18, 0, 0), (date(2026, 3, 10), "night")),
                 ((2026, 3, 11, 0, 30, 0), (date(2026, 3, 10), "night")), ((2026, 3, 1, 0, 0, 0), (date(2026, 2, 28), "night"))]
        for args, want in cases:
            self.assertEqual(A.shift_of(awst(*args)), want, args)

    def test_windows_are_twelve_hours_and_night_crosses_midnight(self):
        s, e = A.shift_window(date(2026, 3, 9), "night")
        self.assertEqual(e - s, 12 * 3600)
        self.assertEqual(A.local(s).hour, 18)
        self.assertEqual(A.local(e).day, 10)
        self.assertEqual(A.local(e).hour, 6)
        s, e = A.shift_window(date(2026, 3, 9), "day")
        self.assertEqual((A.local(s).hour, A.local(e).hour), (6, 18))

    def test_recent_shifts_walk_backwards_without_gaps(self):
        sh = A.recent_shifts(NOW, 5)
        self.assertTrue(sh[0]["in_progress"])
        for a, b in zip(sh, sh[1:]):
            self.assertEqual(b["end"], a["start"])


class ProductionTests(Base):
    def test_cycle_counts_in_the_shift_where_it_is_dumped(self):
        self.cycle("HT-01", awst(2026, 3, 9, 17, 59, 59), 200)
        self.cycle("HT-01", awst(2026, 3, 9, 18, 0, 0), 210, "waste")
        self.cycle("HT-02", awst(2026, 3, 10, 4, 0), 220)
        day, night = A.shift_window(date(2026, 3, 9), "day"), A.shift_window(date(2026, 3, 9), "night")
        self.assertEqual(A.production(self.ops, *day)["tonnes"], 200)
        p = A.production(self.ops, night[0], night[1], NOW)
        self.assertEqual((p["tonnes"], p["cycles"]), (430, 2))
        self.assertEqual(p["by_material"], {"waste": 210, "ore": 220})
        self.assertEqual({t["equipment_id"] for t in p["by_truck"]}, {"HT-01", "HT-02"})

    def test_invalid_cycles_are_rejected_not_counted(self):
        for bad in ({"payload_t": -5}, {"payload_t": 9999}, {"material": "gold"}, {"cycle_end": "yesterday"}, {"equipment_id": "PU-01"}):
            body = {"equipment_id": "HT-01", "cycle_end": utc_iso(NOW - 600), "cycle_s": 900, "payload_t": 200, "material": "ore", "route": "R", **bad}
            self.assertGreaterEqual(self.ops.ingest_cycle(body)[0], 400)
        self.assertEqual(A.production(self.ops, NOW - 3600, NOW)["tonnes"], 0)

    def test_duplicate_cycle_is_ignored(self):
        self.cycle("HT-01", NOW - 600)
        self.cycle("HT-01", NOW - 600)
        self.assertEqual(A.production(self.ops, NOW - 3600, NOW)["cycles"], 1)

    def test_shift_report_attainment_and_comparison(self):
        for i in range(10):
            self.cycle("HT-01", awst(2026, 3, 9, 19 + i % 5, i), 200)
        for i in range(4):
            self.cycle("HT-01", awst(2026, 3, 8, 19 + i, 0), 200)
        rep = A.shift_report(self.ops, date(2026, 3, 9), "night", NOW)
        self.assertEqual(rep["production"]["tonnes"], 2000)
        self.assertEqual(rep["production"]["previous_tonnes"], 800)
        self.assertEqual(rep["production"]["change_pct"], 150.0)
        self.assertEqual(rep["production"]["attainment_pct"], round(100 * 2000 / 46000, 1))
        self.assertTrue(rep["in_progress"])
        rows = list(csv.reader(io.StringIO(A.shift_report_csv(rep))))
        self.assertIn(["production", "tonnes", "2000.0"], rows)
        self.assertIn("Synthetic data", A.shift_report_html(rep))


class EquipmentTimeTests(Base):
    def feed(self, off_from=NOW - 7200, off_to=NOW - 5400, start=NOW - 3 * 3600):
        t = start
        while t <= NOW:
            off = off_from <= t < off_to
            self.ops.ingest(reading("HT-01", t, engine_on=not off, speed_kph=0.0 if off else 30.0))
            t += 60

    def test_unplanned_downtime_availability_mtbf_mttr(self):
        self.feed()
        m = next(x for x in A.equipment_time(self.ops, NOW - 3 * 3600, NOW)["equipment"] if x["equipment_id"] == "HT-01")
        self.assertAlmostEqual(m["down_unplanned_h"], 0.5, places=1)
        self.assertEqual(m["stoppages"], 1)
        self.assertAlmostEqual(m["availability_pct"], 100 * 2.5 / 3, delta=1)
        self.assertAlmostEqual(m["mttr_h"], 0.5, places=1)
        self.assertAlmostEqual(m["mtbf_h"], 2.5, delta=0.1)
        self.assertEqual(m["down_planned_h"], 0)

    def test_planned_maintenance_is_not_counted_against_availability(self):
        self.feed()
        st, wo = self.erp.create_work_order({"external_ref": "P1", "asset_no": "AST-10001", "title": "Service", "priority": "low",
                                             "category": "planned", "scheduled_start": utc_iso(NOW - 8000), "scheduled_end": utc_iso(NOW - 5000)})
        self.assertEqual(st, 201)
        self.ops.work_orders(fresh=True)
        m = next(x for x in A.equipment_time(self.ops, NOW - 3 * 3600, NOW)["equipment"] if x["equipment_id"] == "HT-01")
        self.assertAlmostEqual(m["down_planned_h"], 0.5, places=1)
        self.assertAlmostEqual(m["down_unplanned_h"], 0, places=1)
        self.assertEqual(m["stoppages"], 0)
        self.assertAlmostEqual(m["availability_pct"], 100.0, delta=0.5)

    def test_telemetry_gap_is_no_data_not_downtime(self):
        t = NOW - 3600
        for i in range(10):
            self.ops.ingest(reading("HT-02", t + i * 60))
        for i in range(10):
            self.ops.ingest(reading("HT-02", t + 2400 + i * 60))
        m = next(x for x in A.equipment_time(self.ops, NOW - 3600, NOW)["equipment"] if x["equipment_id"] == "HT-02")
        self.assertGreater(m["no_data_h"], 0.3)
        self.assertEqual(m["down_unplanned_h"], 0)
        self.assertLess(m["coverage_pct"], 100)

    def test_window_is_clipped_to_now(self):
        self.feed()
        e = A.equipment_time(self.ops, NOW - 3600, NOW + 7200, NOW)
        self.assertAlmostEqual(e["window_h"], 1.0, places=2)


class FuelTests(Base):
    def test_litres_from_level_drop_ignores_refuelling_and_flags_abnormal_loss(self):
        tank = next(r["tank_l"] for r in self.ops._rows("SELECT tank_l FROM equipment WHERE id='HT-01'"))
        level, t = 80.0, NOW - 3600
        for i in range(61):                                    # 1 hour, one reading per minute, 5% per hour burn
            self.ops.ingest(reading("HT-01", t + i * 60, fuel_pct=round(level - 5 * i / 60, 2)))
        f = A.fuel(self.ops, NOW - 3600, NOW)
        m = next(x for x in f["equipment"] if x["equipment_id"] == "HT-01")
        self.assertAlmostEqual(m["litres"], 5 * tank / 100, delta=tank * 0.01)
        self.assertEqual(m["abnormal_l"], 0)
        # refuel then a steep leak
        t2 = NOW - 1800
        for i in range(31):
            self.ops.ingest(reading("HT-02", t2 + i * 60, fuel_pct=round(95 - i * 1.0, 1)))      # 60% per hour
        m2 = next(x for x in A.fuel(self.ops, NOW - 1800, NOW)["equipment"] if x["equipment_id"] == "HT-02")
        self.assertGreater(m2["abnormal_l"], 0)

    def test_rising_level_counts_nothing(self):
        for i in range(31):
            self.ops.ingest(reading("HT-03", NOW - 1800 + i * 60, fuel_pct=30 + i))
        self.assertEqual(A.fuel(self.ops, NOW - 1800, NOW)["litres"], 0)


class FinanceTests(Base):
    def seed(self):
        t = NOW - 6 * 3600
        while t <= NOW:
            for eid in ("HT-01", "HT-02"):
                self.ops.ingest(reading(eid, t, fuel_pct=round(90 - (t - (NOW - 6 * 3600)) / 3600 * 6, 2), speed_kph=30 if int(t) % 1200 else 0))
            t += 60
        for i in range(12):
            self.cycle("HT-01", NOW - 6 * 3600 + 1800 * (i + 1) - 1, 200)

    def test_costs_use_disjoint_categories_and_deferred_is_not_added(self):
        self.seed()
        st, wo = self.erp.create_work_order({"external_ref": "C1", "asset_no": "AST-10001", "title": "x", "priority": "high",
                                             "requested_at": utc_iso(NOW - 3 * 3600)})
        self.erp.complete(wo["id"], utc_iso(NOW - 3600), 4.0, 1000.0)
        self.ops.work_orders(fresh=True)
        c = finance.costs(self.ops, NOW - 6 * 3600, NOW, NOW)
        f = c["figures"]
        self.assertAlmostEqual(f["total_cost"]["value"], f["fuel_cost"]["value"] + f["maintenance_labour_cost"]["value"]
                               + f["maintenance_material_cost"]["value"] + f["operating_cost"]["value"], places=1)
        self.assertEqual(f["maintenance_material_cost"]["value"], 1000.0)
        self.assertEqual(f["maintenance_labour_cost"]["value"], 4.0 * 135.0)
        self.assertEqual((f["maintenance_material_cost"]["basis"], f["fuel_cost"]["basis"]), ("recorded", "calculated"))
        self.assertEqual(c["deferred"]["tonnes"]["basis"], "estimated")
        self.assertIn("not confirmed lost revenue", c["deferred"]["margin_exposure"]["note"])
        wf = c["waterfall"]
        self.assertAlmostEqual(wf[0]["value"] + sum(s["value"] for s in wf[1:-1]), wf[-1]["value"], places=1)

    def test_scenario_arithmetic_and_validation(self):
        self.seed()
        base = finance.scenario(self.ops, NOW - 6 * 3600, NOW, 0, 0, 0, NOW)
        self.assertEqual(base["result"]["fuel_cost_change"], 0)
        up = finance.scenario(self.ops, NOW - 6 * 3600, NOW, 10, 0, 0, NOW)
        self.assertAlmostEqual(up["result"]["fuel_cost"], base["baseline"]["fuel_cost"] * 1.1, places=1)
        idle = finance.scenario(self.ops, NOW - 6 * 3600, NOW, 0, 50, 0, NOW)
        self.assertAlmostEqual(base["baseline"]["fuel_cost"] - idle["result"]["fuel_cost"],
                               base["baseline"]["idle_litres"] * 0.5 * 1.85, places=1)
        avail = finance.scenario(self.ops, NOW - 6 * 3600, NOW, 0, 0, 5, NOW)
        self.assertGreater(avail["result"]["extra_tonnes"], 0)
        self.assertEqual(avail["basis"], "hypothetical")
        for bad in ({"fuel_price_pct": 500}, {"idle_reduction_pct": -1}, {"availability_gain_pts": "x"}):
            with self.assertRaises(ValueError):
                finance.scenario(self.ops, NOW - 3600, NOW, **bad)


class HealthTests(Base):
    def test_score_is_explainable_and_handles_missing_data(self):
        t = NOW - 6 * 3600
        while t <= NOW:
            self.ops.ingest(reading("HT-01", t, engine_temp_c=80))
            t += 120
        scores = {h["equipment_id"]: h for h in A.health(self.ops, NOW)}
        good, bare = scores["HT-01"], scores["HT-03"]
        self.assertGreater(good["score"], 90)
        self.assertEqual(sum(c["weight"] for c in good["components"]), 100 - sum(A.HEALTH_WEIGHTS[m] for m in good["missing"]))
        self.assertIn("temperature", bare["missing"])
        self.assertLess(bare["confidence_pct"], 100)
        for c in good["components"]:
            self.assertTrue(c["definition"] and c["evidence"])

    def test_overheating_machine_scores_lower_and_snapshot_explains_change(self):
        t = NOW - 6 * 3600
        while t <= NOW - 3600:
            self.ops.ingest(reading("HT-01", t, engine_temp_c=80))
            t += 120
        before = {h["equipment_id"]: h for h in A.health(self.ops, NOW - 3600, snapshot=True)}["HT-01"]["score"]
        t = NOW - 3600
        while t <= NOW:
            self.ops.ingest(reading("HT-01", t, engine_temp_c=118))
            t += 120
        after = {h["equipment_id"]: h for h in A.health(self.ops, NOW)}["HT-01"]
        self.assertLess(after["score"], before)
        self.assertRegex(after["change"]["reason"], r"^(alerts|temperature|availability) fell$")
        self.assertLess(after["change"]["delta"], 0)


class RuleTests(Base):
    def test_temperature_trend_and_repeated_faults_and_missing_telemetry(self):
        for i in range(40):                                   # warming 0.5 C per minute, still below the limit
            self.ops.ingest(reading("HT-01", NOW - 2400 + i * 60, engine_temp_c=70 + i * 0.5))
        self.ops.ingest(reading("HT-02", NOW - 1500))
        kinds = {(a["type"], a["equipment_id"]) for a in A.anomalies(self.ops, NOW)}
        self.assertIn(("temperature_trend", "HT-01"), kinds)
        self.assertIn(("missing_telemetry", "HT-02"), kinds)

    def test_inconsistent_sensor_is_rejected_at_ingestion_and_logged(self):
        st, resp = self.ops.ingest(reading("HT-01", NOW - 60, engine_on=False, speed_kph=20))
        self.assertEqual(st, 400)
        self.assertEqual(self.ops.stats()["rejected"], 1)


class DataQualityTests(Base):
    def test_investigation_never_changes_source_history(self):
        for i in range(3):
            self.ops.ingest(reading("HT-01", NOW - 100 - i, engine_temp_c=999))
        before = self.ops._rows("SELECT * FROM rejected ORDER BY id")
        issue = dq.issues(self.ops)[0]
        self.assertEqual(issue["occurrences"], 3)
        ev = dq.investigate(self.ops, issue["id"])
        self.assertEqual(len(ev["evidence"]), 3)
        upd = dq.update(self.ops, issue["id"], "resolved", "sensor recalibrated", "analyst")
        self.assertEqual((upd["status"], upd["resolved_by"]), ("resolved", "analyst"))
        self.assertEqual(self.ops._rows("SELECT * FROM rejected ORDER BY id"), before)
        self.ops.ingest(reading("HT-01", NOW - 50, engine_temp_c=999))                # recurs: a resolved issue reopens
        self.assertEqual(dq.issues(self.ops, "open")[0]["id"], issue["id"])
        with self.assertRaises(ValueError):
            dq.update(self.ops, issue["id"], "deleted", "", "x")
        self.assertIsNone(dq.update(self.ops, 9999, "open", "", "x"))

    def test_summary_percentages(self):
        for i in range(8):
            self.ops.ingest(reading("HT-01", NOW - 600 + i * 60))
        self.ops.ingest(reading("HT-01", NOW - 600))                                  # duplicate
        self.ops.ingest(reading("HT-01", NOW - 30, fuel_pct=500))                     # rejected
        s = dq.summary(self.ops, NOW)
        self.assertEqual((s["accepted"], s["rejected"], s["duplicates"]), (8, 1, 1))
        self.assertEqual(s["accepted_pct"], 80.0)


if __name__ == "__main__":
    unittest.main()
