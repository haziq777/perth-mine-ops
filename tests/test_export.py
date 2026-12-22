import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops import export  # noqa: E402
from minops.db import utc_iso  # noqa: E402
from test_analytics import NOW, Base, awst, reading  # noqa: E402


class ExportTests(Base):
    def populate(self):
        t = NOW - 4 * 3600
        while t <= NOW:
            off = NOW - 3 * 3600 <= t < NOW - 2.5 * 3600
            self.ops.ingest(reading("HT-01", t, engine_on=not off, speed_kph=0.0 if off else 25.0, fuel_pct=round(90 - (t - (NOW - 4 * 3600)) / 3600 * 5, 2)))
            t += 60
        self.ops.ingest(reading("HT-01", NOW - 100, engine_temp_c=999))                       # one rejected
        self.cycle("HT-01", awst(2026, 3, 10, 2, 0, 0), 205.5)                               # 02:00 AWST: belongs to the 9 March night shift
        self.cycle("HT-01", awst(2026, 3, 9, 12, 0, 0), 190.0, "waste")                      # day shift
        self.ops.ingest(reading("HT-02", NOW - 900, engine_temp_c=125))
        self.ops.flush_outbox()
        wo = self.erp.list_work_orders()[0]
        self.erp.complete(wo["id"], utc_iso(NOW - 600), 2.0, 300.0)
        self.erp.create_work_order({"external_ref": "P", "asset_no": "AST-10001", "title": "svc", "priority": "low", "category": "planned",
                                    "scheduled_start": utc_iso(NOW - 3 * 3600 - 60), "scheduled_end": utc_iso(NOW - 2 * 3600)})
        self.ops.work_orders(fresh=True)

    def test_reconciliation_passes_and_keys_resolve(self):
        self.populate()
        t = export.build(self.ops)
        self.assertEqual([r for r in t["export_reconciliation"][1] if r[3] != "PASS"], [])
        for name in ("fact_telemetry", "fact_production", "fact_equipment_state", "fact_work_order", "fact_alert"):
            ids = [r[0] for r in t[name][1]]
            self.assertEqual(len(ids), len(set(ids)), f"{name} grain: id must be unique")
        self.assertEqual(sum(r[9] for r in t["fact_production"][1]), 395.5)

    def test_overnight_cycle_is_assigned_to_the_shift_it_belongs_to(self):
        self.populate()
        cols, rows = export.build(self.ops)["fact_production"]
        c = dict(zip(cols, [r for r in rows if r[9] == 205.5][0]))
        self.assertEqual((c["local_date_key"], c["shift_date_key"], c["shift_key"]), (20260310, 20260309, 2))
        d = dict(zip(cols, [r for r in rows if r[9] == 190.0][0]))
        self.assertEqual((d["shift_date_key"], d["shift_key"], d["material_key"]), (20260309, 1, 2))

    def test_downtime_is_split_planned_and_unplanned(self):
        self.populate()
        cols, rows = export.build(self.ops)["fact_equipment_state"]
        down = [dict(zip(cols, r)) for r in rows if r[cols.index("state")] == "down"][0]
        self.assertAlmostEqual(down["duration_h"], 0.5, places=1)
        self.assertAlmostEqual(down["planned_down_h"], 0.5, places=1)
        self.assertAlmostEqual(down["unplanned_down_h"], 0.0, places=1)

    def test_maintenance_cost_labels_calculated_vs_recorded(self):
        self.populate()
        cols, rows = export.build(self.ops)["fact_maintenance_cost"]
        self.assertIn("labour_cost_calculated", cols)
        self.assertIn("material_cost_recorded", cols)
        r = dict(zip(cols, rows[0]))
        self.assertEqual((r["labour_hours"], r["labour_cost_calculated"], r["material_cost_recorded"], r["total_cost"]), (2.0, 270.0, 300.0, 570.0))

    def test_incremental_export_returns_only_newer_facts_and_full_dimensions(self):
        self.populate()
        full, inc = export.build(self.ops), export.build(self.ops, utc_iso(NOW - 3600))
        self.assertLess(len(inc["fact_telemetry"][1]), len(full["fact_telemetry"][1]))
        self.assertTrue(all(r[4] >= utc_iso(NOW - 3600) for r in inc["fact_telemetry"][1]))
        self.assertEqual(len(inc["dim_equipment"][1]), len(full["dim_equipment"][1]))
        self.assertEqual([r for r in inc["export_reconciliation"][1] if r[3] != "PASS"], [])
        first = export.build(self.ops, None)["fact_production"][1]
        self.assertEqual({r[0] for r in first}, {r[0] for r in full["fact_production"][1]})

    def test_write_all_manifest_and_files(self):
        import json
        self.populate()
        out = os.path.join(self.tmp.name, "exp")
        counts = export.write_all(self.ops, out)
        with open(os.path.join(out, "manifest.json")) as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["row_counts"], counts)
        self.assertEqual(manifest["reconciliation_failures"], [])
        self.assertTrue(manifest["synthetic_data"])
        for name in counts:
            self.assertTrue(os.path.exists(os.path.join(out, name + ".csv")))

    def test_original_tables_and_columns_preserved(self):
        t = export.build(self.ops)
        for name in ("dim_equipment", "dim_date", "dim_rule", "fact_telemetry", "fact_alert", "fact_work_order", "fact_rejected_reading"):
            self.assertIn(name, t)
        self.assertEqual(t["dim_equipment"][0][:8], ["equipment_key", "equipment_id", "name", "type", "site", "erp_asset_no", "temp_limit_c", "fuel_low_pct"])


if __name__ == "__main__":
    unittest.main()
