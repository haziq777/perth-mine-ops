import os
import re
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build_demo  # noqa: E402


class DemoBuildTests(unittest.TestCase):
    def test_snapshot_file_names_are_filesystem_safe_and_stable(self):
        self.assertEqual(build_demo.key("/api/production?hours=24"), "_api_production_hours_24")
        self.assertEqual(build_demo.key("/api/history?equipment_id=HT-01&minutes=30"), "_api_history_equipment_id_HT-01_minutes_30")
        self.assertNotIn("/", build_demo.key("/export/fact_alert.csv"))

    def test_copilot_questions_match_regardless_of_case_and_punctuation(self):
        self.assertEqual(build_demo.norm("Which machines are AT risk?"), build_demo.norm("which machines are at risk"))

    def test_every_fixed_read_path_used_by_the_pages_is_captured(self):
        """A page that asks for a path the builder never records would show an error in the public demo."""
        src = open(os.path.join(ROOT, "tools", "build_demo.py")).read()
        used = set()
        for fn in os.listdir(os.path.join(ROOT, "static", "js", "pages")):
            used |= set(re.findall(r'api\("(/api/[^"$`]+)"\)', open(os.path.join(ROOT, "static", "js", "pages", fn)).read()))
        used |= set(re.findall(r'api\("(/api/[^"$`]+)"\)', open(os.path.join(ROOT, "static", "js", "main.js")).read()))
        writes = {"/api/logout", "/api/me/password", "/api/sim/fault", "/api/sim/erp", "/api/copilot", "/api/demo/reset",
                  "/api/integration/flush", "/api/integration/reconcile", "/api/me"}
        missing = sorted(p for p in used - writes if p.split("?")[0].replace("/api/", "") not in src)
        self.assertEqual(missing, [], "paths the demo build does not record")


if __name__ == "__main__":
    unittest.main()
