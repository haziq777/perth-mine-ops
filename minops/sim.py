"""Synthetic fleet simulator. All machine data is invented; only the map geometry is real (OpenStreetMap).

Trucks drive back and forth along real mapped haul roads (static/site.json): load at one end, haul,
dump at the other, return. Faults can be injected (overheat, fuel drain, idle), and the simulator also
emits deliberately bad and duplicate readings so the ingestion API's data-quality handling has work to do.
"""
import json
import math
import random
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config
from .db import utc_iso
from .ops import EQUIPMENT

SITE_PATH = Path(__file__).resolve().parent.parent / "static" / "site.json"
FAULTS = ("overheat", "fuel_drain", "idle")
ROUTE_LEN_M = 4500          # use the first 4.5 km of each mapped haul road
LOADED_KPH, EMPTY_KPH = 35.0, 55.0
LOAD_S, DUMP_S = 90.0, 60.0

# which mapped road each truck works on
ASSIGN = {"HT-01": "HAUL-A", "HT-02": "HAUL-A", "HT-03": "HAUL-A", "HT-04": "HAUL-B", "HT-05": "HAUL-B", "LD-01": "HAUL-A"}


def _metres(a, b):
    return math.hypot((a[0] - b[0]) * 111320.0, (a[1] - b[1]) * 111320.0 * math.cos(math.radians(a[0])))


class Route:
    """A polyline with cumulative distance, truncated to ROUTE_LEN_M."""

    def __init__(self, coords, limit=ROUTE_LEN_M):
        pts, cum = [coords[0]], [0.0]
        for p in coords[1:]:
            step = _metres(pts[-1], p)
            if cum[-1] + step >= limit:
                f = (limit - cum[-1]) / step if step else 0
                pts.append([pts[-1][0] + (p[0] - pts[-1][0]) * f, pts[-1][1] + (p[1] - pts[-1][1]) * f])
                cum.append(float(limit))
                break
            pts.append(p)
            cum.append(cum[-1] + step)
        self.pts, self.cum, self.length = pts, cum, cum[-1]

    def at(self, d):
        d = max(0.0, min(self.length, d))
        lo, hi = 0, len(self.cum) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if self.cum[mid] <= d else (lo, mid)
        seg = self.cum[hi] - self.cum[lo]
        f = (d - self.cum[lo]) / seg if seg else 0
        a, b = self.pts[lo], self.pts[hi]
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


def load_site():
    return json.loads(SITE_PATH.read_text())


class Machine:
    def __init__(self, eid, mtype, temp_limit, rng, route=None, fixed=None):
        self.id, self.type, self.temp_limit, self.rng = eid, mtype, temp_limit, rng
        self.route, self.fixed = route, fixed
        self.temp = 78 + rng.random() * 8
        self.fuel = 55 + rng.random() * 40
        self.hours = 4000 + rng.random() * 3000
        self.d = rng.random() * (route.length if route else 0)
        self.dir = rng.choice([1, -1])          # +1 hauling out loaded, -1 returning empty
        self.dwell = 0.0
        self.last_ts = None
        self.fault = None                       # (kind, until_epoch or None)

    def advance(self, dt):
        """Move along the road for dt seconds; returns current speed in km/h."""
        speed = 0.0
        while dt > 0 and self.route:
            if self.dwell > 0:
                used = min(self.dwell, dt)
                self.dwell -= used
                dt -= used
                speed = 0.0
                continue
            kph = (LOADED_KPH if self.dir > 0 else EMPTY_KPH) * (0.92 + 0.16 * self.rng.random())
            mps = kph / 3.6
            room = (self.route.length - self.d) if self.dir > 0 else self.d
            t_to_end = room / mps
            if t_to_end > dt:
                self.d += self.dir * mps * dt
                return kph
            self.d += self.dir * room
            dt -= t_to_end
            self.dwell = DUMP_S if self.dir > 0 else LOAD_S      # dump at the far end, load at the pit end
            self.dir = -self.dir
            speed = 0.0
        return speed

    def position(self):
        if self.fixed:
            return self.fixed
        return self.route.at(self.d)


class Simulator:
    def __init__(self, seed=42, site=None):
        self.rng = random.Random(seed)
        self.site = site or load_site()
        routes = {k: Route(v["coords"]) for k, v in self.site["routes"].items()}
        pits = [a for a in self.site["areas"] if a["kind"] == "pit"]
        south = max(pits, key=lambda a: len(a["coords"])) if pits else None
        edge = south["coords"] if south else self.site["routes"]["HAUL-A"]["coords"]
        # dewatering sumps: the pit-edge vertex closest to the start of each haul road
        pump_pos = [min(edge, key=lambda v, st=routes[k].pts[0]: _metres(v, st)) for k in ("HAUL-A", "HAUL-B")]
        self.machines = {}
        pumps = iter(pump_pos)
        for eid, _, t, _, tl, *_ in EQUIPMENT:
            if t == "pump":
                self.machines[eid] = Machine(eid, t, tl, self.rng, fixed=tuple(next(pumps)))
            else:
                self.machines[eid] = Machine(eid, t, tl, self.rng, route=routes[ASSIGN.get(eid, "HAUL-A")])
        self.fuel_low = {row[0]: row[5] for row in EQUIPMENT}
        self.lock = threading.Lock()
        self.live = False

    # -- fault control (dashboard buttons and the work-order-completed hook) --
    def set_fault(self, eid, kind, until=None):
        with self.lock:
            m = self.machines.get(eid)
            if not m or (kind not in FAULTS and kind != "clear"):
                return False
            m.fault = None if kind == "clear" else (kind, until)
            return True

    def clear_faults(self, eid):
        """Called when the ERP completes a work order: the machine is repaired / refuelled."""
        with self.lock:
            m = self.machines.get(eid)
            if m and m.fault and m.fault[0] in ("overheat", "fuel_drain"):
                m.fault = None
            if m and m.fuel < self.fuel_low[eid] + config.FUEL_RECOVER_MARGIN_PCT:
                m.fuel = 95.0

    # -- one reading ------------------------------------------------------------------
    def reading(self, eid, epoch):
        with self.lock:
            m = self.machines[eid]
            dt = 0 if m.last_ts is None else max(0, epoch - m.last_ts)
            m.last_ts = epoch
            if m.fault and m.fault[1] is not None and epoch >= m.fault[1]:
                m.fault = None
            kind = m.fault[0] if m.fault else None
            rng = self.rng

            if m.type == "pump":
                (lat, lon), speed, on = m.position(), 0.0, True
                target = 62 + rng.gauss(0, 1.5)
                burn = 2.2
            elif m.type == "loader":
                lat, lon = m.route.at(rng.uniform(0, 25))          # works the face at the pit end of the road
                on = True
                speed = 0.0 if kind == "idle" else rng.choice([3.0, 4.0, 5.0, 6.0])
                target = 80 + (0 if speed == 0 else 12) + rng.gauss(0, 1.2)
                burn = 3.5 if speed == 0 else 6.0
            else:
                on = True
                speed = 0.0 if kind == "idle" else m.advance(dt)
                lat, lon = m.position()
                target = 79 + (0 if speed == 0 else 4 + speed * 0.12) + rng.gauss(0, 1.0)   # normal running stays well under the limit
                burn = 6.0 if speed else 3.5
            if kind == "overheat":
                target = m.temp_limit + 18
            if kind == "fuel_drain":
                burn = 85.0
            m.temp += (target - m.temp) * (0.35 if dt else 0) + rng.gauss(0, 0.2)
            m.fuel = max(0.5, m.fuel - burn * dt / 3600)
            if m.fuel < 22 and kind != "fuel_drain":    # routine refuelling happens well before the alert level
                m.fuel = 94.0
            m.hours += dt / 3600
            return {"equipment_id": eid, "ts": utc_iso(epoch), "engine_temp_c": round(m.temp, 1),
                    "fuel_pct": round(m.fuel, 1), "engine_hours": round(m.hours, 3),
                    "lat": round(lat, 6), "lon": round(lon, 6), "speed_kph": round(speed, 1), "engine_on": on}

    def noisy(self, r, rate=0.025):
        """Occasionally corrupt or repeat a reading, like a flaky telemetry link would."""
        x = self.rng.random()
        if x < rate / 2:
            bad = dict(r)
            choice = self.rng.choice(["temp", "missing", "unknown", "future"])
            if choice == "temp":
                bad["engine_temp_c"] = 999
            elif choice == "missing":
                bad.pop("fuel_pct")
            elif choice == "unknown":
                bad["equipment_id"] = "HT-99"
            else:
                bad["ts"] = utc_iso(time.time() + 7200)
            return [bad]
        if x < rate:
            return [r, dict(r)]            # same reading delivered twice
        return [r]

    # -- history for the first run ----------------------------------------------------
    def backfill(self, ingest, now, hours=24, step=180):
        """Feed `hours` of history through the same ingest path as live data."""
        start = now - hours * 3600
        plan = [   # scripted incidents so the history has a story
            ("HT-04", "overheat", now - 9 * 3600, now - 8 * 3600 + 1200),
            ("LD-01", "fuel_drain", now - 5 * 3600, now - 4.5 * 3600),
            ("HT-02", "idle", now - 3 * 3600, now - 2.4 * 3600),
            ("HT-05", "idle", now - 1200, None),               # still idling when live data starts
        ]
        t = start
        while t <= now - 1:
            for eid, kind, a, b in plan:
                m = self.machines[eid]
                if a <= t < a + step and not m.fault:
                    m.fault = (kind, b)
                    if kind == "fuel_drain":
                        m.fuel = min(m.fuel, 40.0)
            for eid in self.machines:
                for r in self.noisy(self.reading(eid, t), rate=0.012):
                    ingest(r)
            t += step

    # -- live loop over real HTTP ---------------------------------------------------------
    def run_live(self, ops_url, interval=3.0, stop=None):
        stop = stop or threading.Event()
        self.live = True
        while not stop.is_set():
            now = time.time()
            for eid in list(self.machines):
                for r in self.noisy(self.reading(eid, now)):
                    try:
                        req = urllib.request.Request(ops_url + "/telemetry", method="POST",
                                                     data=json.dumps(r).encode(),
                                                     headers={"Content-Type": "application/json"})
                        urllib.request.urlopen(req, timeout=3).read()
                    except urllib.error.HTTPError:
                        pass               # rejections are expected; the API already logged them
                    except OSError:
                        pass
            stop.wait(interval)
