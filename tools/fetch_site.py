"""Build static/site.json from OpenStreetMap (Overpass API).

Run once:  python3 tools/fetch_site.py
Pulls the mapped pit, quarry, plant and road outlines around a real site in Western Australia, and picks two
mapped haul roads as the routes the simulated trucks drive. Geometry (c) OpenStreetMap contributors, ODbL.
The machines, readings and work orders that use this map are synthetic.
"""
import json
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BBOX = (-32.79, 116.32, -32.66, 116.40)   # south, west, north, east
ROUTE_IDS = {"HAUL-A": 1113540374, "HAUL-B": 77390114}   # OSM ways named "Haul Road"
OUT = Path(__file__).resolve().parent.parent / "static" / "site.json"
ENDPOINT = "https://overpass-api.de/api/interpreter"


def q_text():
    s, w, n, e = BBOX
    return (f'[out:json][timeout:60];(way["landuse"~"quarry|industrial"]({s},{w},{n},{e});'
            f'way["highway"~"track|service|unclassified|tertiary|secondary"]({s},{w},{n},{e}););out geom tags;')


def query():
    q = q_text()
    req = urllib.request.Request(ENDPOINT, data=urllib.parse.urlencode({"data": q}).encode(),
                                 headers={"User-Agent": "perth-mine-ops-demo/1.0 (portfolio project)"})
    for attempt in range(5):
        try:
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    return json.load(r)
            except (ssl.SSLError, urllib.error.URLError) as ex:
                if "CERTIFICATE_VERIFY_FAILED" not in str(ex):
                    raise
                # python.org builds on macOS ship without a CA bundle; curl verifies certificates properly
                out = subprocess.run(["curl", "-sS", "-f", "-m", "90", "-A", req.get_header("User-agent"),
                                      "--data-urlencode", "data=" + q_text(), ENDPOINT],
                                     capture_output=True, check=True)
                return json.loads(out.stdout)
        except Exception as ex:
            print(f"attempt {attempt + 1} failed: {ex}", file=sys.stderr)
            time.sleep(6)
    raise SystemExit("Overpass API unavailable; try again later")


def pts(way, ndigits=5):
    return [[round(p["lat"], ndigits), round(p["lon"], ndigits)] for p in way["geometry"]]


def main():
    data = query()
    areas, roads, routes = [], [], {}
    for e in data["elements"]:
        t = e.get("tags", {})
        if "landuse" in t:
            name = t.get("name")
            if name and "Pit" in name:
                kind = "pit"
            elif t.get("industrial") == "mineral_processing" or (t["landuse"] == "industrial" and not name):
                kind = "plant"
            elif t["landuse"] == "quarry":
                kind = "waste_or_quarry"
            else:
                kind = "industrial"
            areas.append({"id": e["id"], "name": name or {"waste_or_quarry": "Quarry / waste area", "plant": "Processing area",
                                                         "industrial": "Industrial area"}[kind], "kind": kind, "coords": pts(e)})
        elif "highway" in t:
            roads.append({"id": e["id"], "name": t.get("name"), "kind": t["highway"], "coords": pts(e)})
            for key, oid in ROUTE_IDS.items():
                if e["id"] == oid:
                    routes[key] = {"id": oid, "name": t.get("name", "Haul Road"), "coords": pts(e, 6)}
    missing = set(ROUTE_IDS) - set(routes)
    if missing:
        raise SystemExit(f"route ways not found in OSM data: {missing}")
    site = {
        "name": "Demo site near Boddington, WA",
        "disclaimer": "Map geometry from OpenStreetMap. Machines, readings and work orders are synthetic and are not "
                      "affiliated with any mine operator.",
        "center": [-32.7500, 116.3600], "zoom": 13,
        "attribution": "Map data © OpenStreetMap contributors (ODbL)",
        "areas": areas, "roads": roads, "routes": routes,
    }
    OUT.write_text(json.dumps(site, separators=(",", ":")))
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB): {len(areas)} areas, {len(roads)} roads, routes {list(routes)}")


if __name__ == "__main__":
    main()
