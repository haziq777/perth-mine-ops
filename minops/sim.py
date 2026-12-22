"""Synthetic fleet simulator. All machine data is invented; only the map geometry is real (OpenStreetMap).

Haul trucks drive back and forth along real mapped haul roads (static/site.json): load at one end, haul,
dump at the other, return, and report each completed cycle. Other machine types follow their own simple
patterns (excavators dig at the pit end, dozers work the dump, water trucks run the road, pumps sit on the
pit edge). Faults can be injected (overheat, fuel drain, idle) and planned maintenance can be scripted.
The simulator also emits deliberately bad and duplicate readings so the data-quality handling has work to do.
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
FAULTS = ("overheat", "fuel_drain", "idle", "maintenance")
ROUTE_LEN_M = 4500          # use the first 4.5 km of each mapped haul road
TRIP_AFTER_S = 45           # an engine that stays over its limit this long shuts down to protect itself
FUEL_CUTOFF_PCT = 3.0       # a machine that runs out of fuel stops

# which mapped road each mobile machine works on, and what a road carries
ASSIGN = {"HT-01": "HAUL-A", "HT-02": "HAUL-A", "HT-03": "HAUL-A", "HT-04": "HAUL-B", "HT-05": "HAUL-B",
          "LD-01": "HAUL-A", "EX-01": "HAUL-A", "EX-02": "HAUL-B", "WT-01": "HAUL-B", "DZ-01": "HAUL-B"}
MATERIAL = {"HAUL-A": "ore", "HAUL-B": "waste"}
# loaded kph, empty kph, seconds loading at pit end, seconds dumping at far end
MOTION = {"haul_truck": (35.0, 55.0, 90.0, 60.0), "water_truck": (30.0, 45.0, 20.0, 20.0)}
# idle burn, working burn (% of tank per hour)
BURN = {"haul_truck": (3.5, 6.0), "excavator": (3.0, 7.0), "loader": (3.5, 6.0), "pump": (2.2, 2.2),
        "water_truck": (3.0, 7.0), "dozer": (3.5, 9.0)}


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
    def __init__(self, row, rng, route=None, fixed=None, route_name=None):
        self.id, self.type, self.temp_limit, self.rng = row[0], row[2], row[4], rng
        self.tank_l, self.payload_t = row[7], row[8]
        self.route, self.fixed, self.route_name = route, fixed, route_name
        self.loaded_kph, self.empty_kph, self.load_s, self.dump_s = MOTION.get(self.type, (35.0, 55.0, 90.0, 60.0))
        self.temp = 78 + rng.random() * 8
        self.fuel = 55 + rng.random() * 40
        self.hours = 4000 + rng.random() * 3000
        self.d = rng.random() * (route.length if route else 0)
        self.dir = rng.choice([1, -1])          # +1 hauling out loaded, -1 returning empty
        self.dwell = 0.0
        self.last_ts = None
        self.last_dump = None                   # epoch of the previous dump, for cycle time
        self.cycles = []                        # completed cycles waiting to be reported
        self.fault = None                       # (kind, until_epoch or None)
        self.tripped = False                    # protective shutdown in progress
        self.over_s = 0.0                       # seconds spent over the temperature limit

    def advance(self, dt, t_start):
        """Move along the road for dt seconds starting at epoch t_start; returns speed in km/h at the end."""
        speed, t, moved = 0.0, t_start, 0.0
        while dt > 0 and self.route:
            if self.dwell > 0:
                used = min(self.dwell, dt)
                self.dwell -= used
                dt -= used
                t += used
                speed = 0.0
                continue
            kph = (self.loaded_kph if self.dir > 0 else self.empty_kph) * (0.92 + 0.16 * self.rng.random())
            mps = kph / 3.6
            room = (self.route.length - self.d) if self.dir > 0 else self.d
            t_to_end = room / mps
            if t_to_end > dt:
                self.d += self.dir * mps * dt
                return kph
            self.d += self.dir * room
            dt -= t_to_end
            t += t_to_end
            moved = kph                                          # it drove during this step, even if it ends at a stop
            if self.dir > 0:                                     # arrived at the dump: a haul cycle is complete
                if self.type == "haul_truck" and self.last_dump is not None:
                    payload = max(120.0, min(260.0, self.rng.gauss(self.payload_t or 220, 9)))
                    self.cycles.append({"equipment_id": self.id, "cycle_end": utc_iso(t), "cycle_s": round(t - self.last_dump, 1),
                                        "payload_t": round(payload, 1), "material": MATERIAL.get(self.route_name, "waste"),
                                        "route": self.route_name or "HAUL"})
                self.last_dump = t
                self.dwell = self.dump_s
            else:
                self.dwell = self.load_s
            self.dir = -self.dir
            speed = 0.0
        return speed or moved

    def position(self):
        return self.fixed if self.fixed else self.route.at(self.d)


class Simulator:
    def __init__(self, seed=42, site=None):
        self.rng = random.Random(seed)
        self.site = site or load_site()
        routes = {k: Route(v["coords"]) for k, v in self.site["routes"].items()}
        pits = [a for a in self.site["areas"] if a["kind"] == "pit"]
        south = max(pits, key=lambda a: len(a["coords"])) if pits else None
        edge = south["coords"] if south else self.site["routes"]["HAUL-A"]["coords"]
        # dewatering sumps: the pit-edge vertex closest to the start of each haul road
        pump_pos = iter([min(edge, key=lambda v, st=routes[k].pts[0]: _metres(v, st)) for k in ("HAUL-A", "HAUL-B")])
        self.machines = {}
        for row in EQUIPMENT:
            eid, t = row[0], row[2]
            if t == "pump":
                self.machines[eid] = Machine(row, self.rng, fixed=tuple(next(pump_pos)))
            else:
                rn = ASSIGN.get(eid, "HAUL-A")
                self.machines[eid] = Machine(row, self.rng, route=routes[rn], route_name=rn)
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
            if kind == "clear":
                m.tripped, m.over_s = False, 0.0
            return True

    def clear_faults(self, eid):
        """Called when the ERP completes a work order: the machine is repaired / refuelled."""
        with self.lock:
            m = self.machines.get(eid)
            if not m:
                return
            if m.fault and m.fault[0] in ("overheat", "fuel_drain"):
                m.fault = None
            m.tripped, m.over_s = False, 0.0
            if m.fuel < self.fuel_low[eid] + config.FUEL_RECOVER_MARGIN_PCT:
                m.fuel = 95.0

    def drain_cycles(self, eid):
        with self.lock:
            m = self.machines[eid]
            out, m.cycles = m.cycles, []
            return out

    # -- one reading ------------------------------------------------------------------
    def reading(self, eid, epoch):
        with self.lock:
            m = self.machines[eid]
            dt = 0 if m.last_ts is None else max(0, epoch - m.last_ts)
            t_start = epoch - dt
            m.last_ts = epoch
            if m.fault and m.fault[1] is not None and epoch >= m.fault[1]:
                if m.fault[0] in ("overheat", "fuel_drain"):
                    m.tripped, m.over_s = False, 0.0
                m.fault = None
            kind = m.fault[0] if m.fault else None
            rng = self.rng
            idle_burn, work_burn = BURN[m.type]

            # protective shutdowns: sustained over-temperature, or running out of fuel
            if kind == "overheat" and m.temp > m.temp_limit:
                m.over_s += dt
                if m.over_s >= TRIP_AFTER_S:
                    m.tripped = True
            if kind == "fuel_drain" and m.fuel <= FUEL_CUTOFF_PCT:
                m.tripped = True
            stopped = m.tripped or kind == "maintenance"

            on, speed = (not stopped), 0.0
            if m.type == "pump":
                lat, lon = m.position()
                speed = 0.0
                target, burn = 62 + rng.gauss(0, 1.5), (0 if stopped else idle_burn)
            elif m.type in ("excavator", "loader", "dozer"):
                off = {"loader": rng.uniform(0, 25), "excavator": 30 + (EXC_OFFSET.get(eid, 0)) + rng.uniform(0, 10)}.get(
                    m.type, m.route.length - rng.uniform(0, 60))
                lat, lon = m.route.at(off)
                working = not stopped and kind != "idle"
                speed = rng.choice([2.0, 3.0, 4.0, 5.0]) if working else 0.0
                target = 82 + (6 if working else 0) + rng.gauss(0, 1.0)
                burn = 0 if stopped else (work_burn if working else idle_burn)
            else:                                           # haul trucks and water trucks follow the road
                if stopped or kind == "idle":
                    lat, lon = m.position()
                else:
                    speed = m.advance(dt, t_start)
                    lat, lon = m.position()
                target = 79 + (0 if speed == 0 else 4 + speed * 0.12) + rng.gauss(0, 1.0)
                burn = 0 if stopped else (work_burn if speed else idle_burn)
            if kind == "overheat":
                target = m.temp_limit + (6 if m.tripped else 18)
            if kind == "fuel_drain" and not stopped:
                burn = 85.0
            if stopped and kind not in ("overheat",):
                target = 60.0                               # cools down while parked
            m.temp += (target - m.temp) * (0.35 if dt else 0) + rng.gauss(0, 0.2)
            m.fuel = max(0.5, m.fuel - burn * dt / 3600)
            if m.fuel < 22 and kind != "fuel_drain" and not stopped:
                m.fuel = 94.0                               # routine refuelling happens well before the alert level
            if on:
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
    @staticmethod
    def default_plan(now):
        """Scripted incidents so the history has a story: (machine, kind, start, end)."""
        h = 3600
        return [
            ("HT-04", "overheat", now - 52 * h, now - 51 * h),
            ("WT-01", "overheat", now - 60 * h, now - 59.2 * h),
            ("HT-04", "overheat", now - 9 * h, now - 8 * h + 1200),
            ("LD-01", "fuel_drain", now - 5 * h, now - 4.5 * h),
            ("HT-02", "idle", now - 3 * h, now - 2.4 * h),
            ("EX-02", "idle", now - 30 * h, now - 29.3 * h),
            ("HT-03", "maintenance", now - 20 * h, now - 17 * h),       # planned: matching planned work order in the ERP
            ("PU-01", "maintenance", now - 45 * h, now - 43 * h),
            ("HT-05", "idle", now - 1200, None),                         # still idling when live data starts
        ]

    def backfill(self, ingest, now, hours=72, step=300, ingest_cycle=None, plan=None):
        """Feed `hours` of history through the same ingest path as live data."""
        plan = plan if plan is not None else self.default_plan(now)
        t = now - hours * 3600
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
                for cyc in self.drain_cycles(eid):
                    if ingest_cycle:
                        ingest_cycle(cyc)
            t += step

    # -- live loop over real HTTP ---------------------------------------------------------
    def run_live(self, ops_url, interval=3.0, stop=None, device_key=None):
        stop = stop or threading.Event()
        self.live = True
        headers = {"Content-Type": "application/json"}
        if device_key:
            headers["X-Device-Key"] = device_key

        def post(path, body):
            try:
                req = urllib.request.Request(ops_url + path, method="POST", data=json.dumps(body).encode(), headers=headers)
                urllib.request.urlopen(req, timeout=3).read()
            except OSError:                    # includes HTTPError: rejections are expected and the API already logged them
                pass

        while not stop.is_set():
            now = time.time()
            for eid in list(self.machines):
                for r in self.noisy(self.reading(eid, now)):
                    post("/telemetry", r)
                for cyc in self.drain_cycles(eid):
                    post("/production", cyc)
            stop.wait(interval)


EXC_OFFSET = {"EX-01": 0, "EX-02": 0}
