import json
import math
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops.sim import SITE_PATH, Route, Simulator, _metres  # noqa: E402
from minops.ops import EQUIPMENT  # noqa: E402


def dist_to_polyline(pt, poly):
    """Smallest distance in metres from pt to any segment of poly."""
    best = float("inf")
    k = math.cos(math.radians(pt[0]))
    for a, b in zip(poly, poly[1:]):
        ax, ay, bx, by, px, py = a[1] * k, a[0], b[1] * k, b[0], pt[1] * k, pt[0]
        dx, dy = bx - ax, by - ay
        t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(px - (ax + t * dx), py - (ay + t * dy)) * 111320)
    return best


class SiteData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = json.loads(SITE_PATH.read_text())

    def test_site_file_has_real_world_geometry(self):
        s = self.site
        self.assertGreaterEqual(len([a for a in s["areas"] if a["kind"] == "pit"]), 1)
        self.assertGreaterEqual(len(s["roads"]), 10)
        self.assertEqual(set(s["routes"]), {"HAUL-A", "HAUL-B"})
        lat, lon = s["center"]
        self.assertTrue(-33.5 < lat < -32.0 and 115.5 < lon < 117.0, "centre should be in south-west WA")
        for a in s["areas"]:
            self.assertGreaterEqual(len(a["coords"]), 4)
        self.assertIn("OpenStreetMap", s["attribution"])
        self.assertIn("synthetic", s["disclaimer"].lower())

    def test_route_truncation_and_interpolation(self):
        coords = self.site["routes"]["HAUL-A"]["coords"]
        r = Route(coords, limit=1000)
        self.assertAlmostEqual(r.length, 1000, delta=1)
        self.assertEqual(tuple(round(x, 6) for x in r.at(0)), tuple(round(x, 6) for x in coords[0]))
        self.assertLess(_metres(r.at(r.length), r.pts[-1]), 0.5)


class Movement(unittest.TestCase):
    def test_trucks_stay_on_their_mapped_road_and_cover_it(self):
        sim = Simulator()
        t0 = time.time()
        site = sim.site
        for eid in ("HT-01", "HT-04"):
            road = site["routes"]["HAUL-A" if eid == "HT-01" else "HAUL-B"]["coords"]
            seen_d, speeds, prev = [], [], None
            for i in range(1500):                              # about 75 minutes at 3 s
                r = sim.reading(eid, t0 + i * 3)
                self.assertLess(dist_to_polyline((r["lat"], r["lon"]), road), 3.0, f"{eid} left the road")
                if prev:
                    step = _metres(prev, (r["lat"], r["lon"]))
                    self.assertLess(step, 60, "teleported")      # 59 kph over 3 s is about 50 m
                prev = (r["lat"], r["lon"])
                seen_d.append(sim.machines[eid].d)
                speeds.append(r["speed_kph"])
            self.assertGreater(max(seen_d) - min(seen_d), 3500, "should travel most of the route")
            self.assertTrue(any(s == 0 for s in speeds) and any(s > 20 for s in speeds), "loads/dumps and hauls")

    def test_pumps_sit_on_the_pit_edge_and_never_move(self):
        sim = Simulator()
        pit_pts = [p for a in sim.site["areas"] if a["kind"] == "pit" for p in a["coords"]]
        for eid in ("PU-01", "PU-02"):
            a = sim.reading(eid, time.time())
            b = sim.reading(eid, time.time() + 60)
            self.assertEqual((a["lat"], a["lon"]), (b["lat"], b["lon"]))
            self.assertLess(min(_metres((a["lat"], a["lon"]), p) for p in pit_pts), 5)

    def test_every_equipment_has_a_machine_and_valid_readings(self):
        from minops.ops import validate
        sim = Simulator()
        now = time.time()
        for eid, *_ in EQUIPMENT:
            clean, err = validate(sim.reading(eid, now), now)
            self.assertIsNone(err, eid)

    def test_fault_injection_and_recovery_hook(self):
        sim = Simulator()
        now = time.time()
        sim.reading("HT-02", now)
        self.assertTrue(sim.set_fault("HT-02", "overheat"))
        for i in range(1, 30):
            r = sim.reading("HT-02", now + i * 3)
        self.assertGreater(r["engine_temp_c"], 105)
        sim.clear_faults("HT-02")
        for i in range(30, 80):
            r = sim.reading("HT-02", now + i * 3)
        self.assertLess(r["engine_temp_c"], 100)
        self.assertFalse(sim.set_fault("HT-02", "bogus"))


if __name__ == "__main__":
    unittest.main()
