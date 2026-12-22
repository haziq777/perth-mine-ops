import json
import os
import sys
import threading
import unittest
import urllib.request
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from test_analytics import Base, NOW, awst, reading  # noqa: E402
from minops import analytics as A  # noqa: E402
from minops.routes import extension  # noqa: E402
from minops.web import ops_handler, start  # noqa: E402


class ShiftProgressTests(Base):
    def test_in_progress_shift_is_compared_with_the_same_point_of_the_previous_shift(self):
        # NOW is 05:00 on the 10th, 11 of 12 hours into the night shift that began on the 9th
        self.cycle("HT-01", awst(2026, 3, 9, 19, 0), 200)          # current shift
        self.cycle("HT-01", awst(2026, 3, 8, 19, 0), 200)          # previous shift, before the same point
        self.cycle("HT-01", awst(2026, 3, 9, 5, 30), 150)          # previous shift, after the same point: must not count yet
        rep = A.shift_report(self.ops, date(2026, 3, 9), "night", NOW)
        self.assertTrue(rep["in_progress"])
        self.assertEqual(rep["production"]["previous_tonnes"], 200)
        self.assertEqual(rep["production"]["change_pct"], 0)
        self.assertIn("same point", rep["production"]["previous_basis"])

    def test_finished_shift_is_compared_with_the_whole_previous_shift(self):
        self.cycle("HT-01", awst(2026, 3, 8, 19, 0), 200)
        self.cycle("HT-01", awst(2026, 3, 9, 5, 30), 300)
        rep = A.shift_report(self.ops, date(2026, 3, 9), "night", awst(2026, 3, 10, 7, 0))
        self.assertFalse(rep["in_progress"])
        self.assertEqual(rep["production"]["previous_basis"], "full previous shift")

    def test_shifts_before_the_first_reading_report_no_data_instead_of_zero(self):
        self.ops.ingest(reading("HT-01", NOW - 3600))
        srv = start(ops_handler(self.ops, extensions=(extension,)), 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/shifts?n=6", timeout=5) as r:
                shifts = json.load(r)["shifts"]
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertTrue(shifts[0]["has_data"])
        self.assertFalse(shifts[-1]["has_data"])


if __name__ == "__main__":
    unittest.main()
