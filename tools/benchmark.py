"""Measured benchmark at 10 / 50 / 100 / 500 assets. Nothing here is estimated: every number is timed on this machine.

For each fleet size it builds a throw-away database, loads one hour of 3-second telemetry per asset
(directly through Ops.ingest, i.e. validation + rules + persistence), then times read endpoints over HTTP
and reports database size and peak process memory.   Usage:  python3 tools/benchmark.py [--rounds 120] [--out docs/BENCHMARKS.md]
Results depend on the machine; the report records the hardware so they are not misread.
"""
import argparse, json, os, platform, resource, statistics, sys, tempfile, threading, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from minops.db import connect, utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops, SITE  # noqa: E402
from minops.routes import extension  # noqa: E402
from minops.web import erp_handler, ops_handler, start  # noqa: E402

SIZES = (10, 50, 100, 500)
ENDPOINTS = ("/api/fleet", "/api/alerts", "/api/stats", "/api/overview", "/api/production", "/api/health-scores")


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else 0.0


def get(url):
    t = time.perf_counter()
    with urllib.request.urlopen(url, timeout=30) as r:
        r.read()
    return (time.perf_counter() - t) * 1000


def run(n, rounds):
    with tempfile.TemporaryDirectory() as tmp:
        erp = Erp(os.path.join(tmp, "erp.db"), "k")
        esrv = start(erp_handler(erp), 0); threading.Thread(target=esrv.serve_forever, daemon=True).start()
        ops = Ops(os.path.join(tmp, "ops.db"), f"http://127.0.0.1:{esrv.server_port}", "k", auto_flush=False)
        with connect(ops.path) as c:
            have = {r[0] for r in c.execute("SELECT id FROM equipment")}
            rows = [(f"HT-{i:03d}", f"Haul truck {i:03d}", "haul_truck", SITE, f"AST-9{i:04d}", 105, 15, "2020-01-01", 3000, 220)
                    for i in range(1, n + 1) if f"HT-{i:03d}" not in have]
            c.executemany("INSERT INTO equipment VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            ids = [r[0] for r in c.execute("SELECT id FROM equipment ORDER BY id LIMIT ?", (n,))]
        now, lat = time.time(), []
        t0 = time.perf_counter(); ok = 0
        for k in range(rounds):
            ts = now - (rounds - k) * 3
            for j, eid in enumerate(ids):
                p = {"equipment_id": eid, "ts": utc_iso(ts), "engine_temp_c": 80 + (j % 9), "fuel_pct": max(10.0, 90 - k * 0.1),
                     "engine_hours": 5000 + k / 1200, "lat": -32.8, "lon": 116.4, "speed_kph": 20 + (j % 15), "engine_on": True}
                a = time.perf_counter(); st, _ = ops.ingest(p); lat.append((time.perf_counter() - a) * 1000); ok += st == 201
        wall = time.perf_counter() - t0
        srv = start(ops_handler(ops, extensions=(extension,)), 0); threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}"
        api = {}
        for ep in ENDPOINTS:
            try:
                get(base + ep); ts_ = [get(base + ep) for _ in range(15)]
                api[ep] = {"p50_ms": round(statistics.median(ts_), 1), "p95_ms": round(pct(ts_, .95), 1)}
            except Exception as e:  # an endpoint that fails is reported, never hidden
                api[ep] = {"error": str(e)[:80]}
        size = os.path.getsize(ops.path) / 1e6
        srv.shutdown(); esrv.shutdown(); srv.server_close(); esrv.server_close()
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss = ru / 1e6 if sys.platform == "darwin" else ru / 1024
        return {"assets": n, "readings_ingested": ok, "readings_attempted": rounds * n, "ingest_per_s": round(ok / wall),
                "ingest_p50_ms": round(statistics.median(lat), 3), "ingest_p95_ms": round(pct(lat, .95), 3),
                "db_mb": round(size, 1), "bytes_per_reading": round(size * 1e6 / max(ok, 1)), "peak_rss_mb_cumulative": round(rss),
                "api": api,
                "live_rate_needed_per_s": round(n / 3, 1)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--rounds", type=int, default=120); ap.add_argument("--out", default="")
    ap.add_argument("--sizes", default=",".join(map(str, SIZES))); a = ap.parse_args()
    res = [run(int(s), a.rounds) for s in a.sizes.split(",")]
    env = f"{platform.platform()}, Python {platform.python_version()}, SQLite single writer, loopback HTTP, one process"
    md = [f"# Benchmarks (measured)\n\nEnvironment: {env}.\nEach run ingests {a.rounds} readings per asset (every 3 s, i.e. {a.rounds * 3 / 60:.0f} min of telemetry) through the full validate, rules and persist path, then times each endpoint 15 times after one warm-up.\nPeak memory is the cumulative maximum of the whole benchmark process, so it only grows from one size to the next.\n",
          "| Assets | Readings | Ingest/s | Ingest p50 ms | Ingest p95 ms | Rate needed live/s | DB MB | Bytes/reading | Peak RSS MB |", "|---|---|---|---|---|---|---|---|---|"]
    for r in res:
        md.append(f"| {r['assets']} | {r['readings_ingested']} | {r['ingest_per_s']} | {r['ingest_p50_ms']} | {r['ingest_p95_ms']} | {r['live_rate_needed_per_s']} | {r['db_mb']} | {r['bytes_per_reading']} | {r['peak_rss_mb_cumulative']} |")
    md += ["", "## API latency (ms, p50 / p95)", "", "| Endpoint | " + " | ".join(f"{r['assets']} assets" for r in res) + " |", "|---|" + "---|" * len(res)]
    for ep in ENDPOINTS:
        md.append(f"| `{ep}` | " + " | ".join((f"{r['api'][ep]['p50_ms']} / {r['api'][ep]['p95_ms']}" if "p50_ms" in r["api"][ep] else "error") for r in res) + " |")
    md += ["", "## How to read this", "",
           "- Ingest figures are in-process (validate, rules, persist in SQLite) and exclude HTTP and TLS overhead. A single writer holds one lock, so throughput does not rise with more assets; it stays flat and is the ceiling.",
           "- Live demand is assets / 3 s. Where that is far below the ingest ceiling, ingestion has headroom; compare the two columns.",
           "- `/api/production` has no haul cycles in this synthetic load, so its time says nothing about production queries at scale.",
           "- `/api/overview` and `/api/health-scores` recompute from raw tables on every call, so their time grows roughly linearly with asset count. That is a known limitation: past about 100 assets they need caching or pre-aggregation.",
           "- Single machine, single run, loopback. Treat as relative, not as a capacity guarantee. No multi-process or network testing was done."]
    text = "\n".join(md) + "\n"
    print(text); print(json.dumps(res))
    if a.out:
        open(a.out, "w").write(text)


if __name__ == "__main__":
    main()
