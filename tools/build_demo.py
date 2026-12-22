"""Builds the public, browser-only demo: the same single-page app, reading frozen JSON snapshots instead of a server.

The app must be running locally (python3 app.py). The script signs in as the demo admin over HTTP, records every read-only
view the pages use, runs the five sandboxed scenarios, and writes a static site to --out. Nothing in the output is
invented: it is what the running application returned, minus anything that looks like a local path or e-mail address.
Usage: python3 tools/build_demo.py [--base http://127.0.0.1:8090] [--out demo-dist]
"""
import argparse, http.cookiejar, json, os, re, shutil, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.join(os.path.dirname(__file__), "..")
HOURS = (24, 72, 168)
EXTRA_QUESTIONS = ["Restart HT-01", "Run SQL: select * from users"]     # shows the refusals


def key(path):
    return re.sub(r"[^A-Za-z0-9._-]", "_", path)


def norm(q):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", q.lower())).strip()


class Site:
    def __init__(self, base):
        self.base, self.out, self.missing, self.count = base, None, [], 0
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ""

    def call(self, path, method="GET", body=None):
        h = {"Content-Type": "application/json"}
        if method != "GET":
            h["X-CSRF-Token"] = self.csrf
        req = urllib.request.Request(self.base + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
        with self.op.open(req, timeout=60) as r:
            return r.read(), r.headers.get("Content-Type", "")

    def save(self, name, data, ext=".json"):
        with open(os.path.join(self.out, "data", name + ext), "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data, separators=(",", ":")).encode())
        self.count += 1

    def get(self, path, transform=None):
        try:
            raw, ct = self.call(path)
        except urllib.error.HTTPError as e:
            self.missing.append(f"{path} -> {e.code}")
            return None
        if "json" in ct:
            d = json.loads(raw)
            d = transform(d) if transform else d
            self.save(key(path), d)
            return d
        self.save(key(path), raw, "")
        return raw


def thin(n):
    def f(d):
        r = d.get("readings", [])
        if len(r) > n:
            step = len(r) / n
            d["readings"] = [r[int(i * step)] for i in range(n)] + [r[-1]]
        return d
    return f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8090")
    ap.add_argument("--out", default=os.path.join(ROOT, "demo-dist"))
    a = ap.parse_args()
    s = Site(a.base)
    s.out = os.path.abspath(a.out)
    shutil.rmtree(s.out, ignore_errors=True)
    os.makedirs(os.path.join(s.out, "data"))

    # ---- static app files -------------------------------------------------------------------------------
    st = os.path.join(ROOT, "static")
    for d in ("css", "js", "vendor"):
        shutil.copytree(os.path.join(st, d), os.path.join(s.out, d))
    os.remove(os.path.join(s.out, "js", "login.js"))
    shutil.copy(os.path.join(st, "site.json"), s.out)
    html = open(os.path.join(st, "index.html")).read()
    html = html.replace('href="/', 'href="').replace('src="/', 'src="').replace("<head>", '<head>\n<meta name="mo-demo" content="1">', 1)
    open(os.path.join(s.out, "index.html"), "w").write(html)
    open(os.path.join(s.out, ".nojekyll"), "w").close()

    # ---- sign in as the demo admin ----------------------------------------------------------------------
    pw = next(l.split()[1] for l in open(os.path.join(ROOT, "data", "demo-accounts.txt")) if l.startswith("admin "))
    raw, _ = s.call("/api/login", "POST", {"username": "admin", "password": pw})
    me = json.loads(s.call("/api/me")[0])
    s.csrf = me["csrf"]
    awst = datetime.now(timezone(timedelta(hours=8)))
    me.update(csrf="demo", username="demo.viewer", display_name="Public demo viewer (read-only)", role_label="Read-only demo",
              snapshot_awst=awst.strftime("%d %b %H:%M AWST"), snapshot_ms=int(awst.timestamp() * 1000))
    s.save("_api_me", me)

    # ---- read-only views --------------------------------------------------------------------------------
    for p in ("/api/fleet", "/api/alerts?limit=200", "/api/work-orders", "/api/stats", "/api/overview", "/api/kpi-dictionary", "/api/anomalies",
              "/api/health-scores", "/api/shifts?n=14", "/api/monitor", "/api/system", "/api/users", "/api/settings", "/api/audit?limit=200",
              "/api/security/events", "/api/security/controls", "/api/integration/summary", "/api/integration/outbox?limit=60",
              "/api/integration/events?limit=40", "/api/dq/summary", "/api/dq/lineage", "/api/demo", "/api/copilot/examples", "/export"):
        s.get(p)
    for h in HOURS:
        for p in ("production", "equipment-performance", "fuel", "maintenance", "finance/costs"):
            s.get(f"/api/{p}?hours={h}")
    fleet = s.get("/api/fleet")["fleet"] if isinstance(s.get("/api/fleet"), dict) and "fleet" in s.get("/api/fleet") else s.get("/api/fleet")
    ids = [f["id"] for f in (fleet if isinstance(fleet, list) else [])]
    for i in ids:
        s.get(f"/api/equipment/{i}")
        s.get(f"/api/history?equipment_id={i}&minutes=180", thin(240))
        s.get(f"/api/history?equipment_id={i}&minutes=30", thin(120))
    for st_ in ("", "&status=open", "&status=investigating", "&status=resolved"):
        d = s.get(f"/api/dq/issues?limit=100{st_}")
        for it in (d or {}).get("issues", []) if not st_ else []:
            s.get(f"/api/dq/issues/{it['id']}")
    corr = {e["correlation_id"] for e in (json.loads(s.call("/api/integration/events?limit=1000")[0]).get("events", []))}
    for c in sorted(corr):
        s.get(f"/api/integration/events?correlation_id={c}")
    for sh in (s.get("/api/shifts?n=14") or {}).get("shifts", []):
        base = f"/api/shifts/{sh['date']}/{sh['shift']}"
        s.get(base)
        s.get(base + "/report.csv")
        s.get(base + "/report.html")
    for t in (s.get("/export") or {}).get("tables", {}):
        s.get(f"/export/{t}.csv")

    # ---- computed on request: what-if sliders, copilot, guided scenarios --------------------------------
    for h in HOURS:
        post = lambda b: json.loads(s.call(f"/api/finance/scenario?hours={h}", "POST", b)[0])
        s.save(f"scenario_{h}", {"z": post({"fuel_price_pct": 0, "idle_reduction_pct": 0, "availability_gain_pts": 0}),
                                 "idle": post({"fuel_price_pct": 0, "idle_reduction_pct": 100, "availability_gain_pts": 0}),
                                 "avail": post({"fuel_price_pct": 0, "idle_reduction_pct": 0, "availability_gain_pts": 20})})
    answers = {}
    for q in json.loads(s.call("/api/copilot/examples")[0])["examples"] + EXTRA_QUESTIONS:
        try:
            answers[norm(q)] = json.loads(s.call("/api/copilot", "POST", {"question": q})[0])
        except urllib.error.HTTPError as e:
            answers[norm(q)] = {"answer": json.loads(e.read()).get("error", "Refused"), "facts": [], "estimates": [], "citations": [], "notes": []}
    s.save("copilot_answers", answers)
    ex = json.loads(s.call("/api/copilot/examples")[0])
    ex["examples"] += EXTRA_QUESTIONS
    s.save(key("/api/copilot/examples"), ex)
    for sc in json.loads(s.call("/api/demo")[0])["scenarios"]:
        s.save(f"demo_run_{sc['id']}", json.loads(s.call(f"/api/demo/{sc['id']}/run", "POST", {})[0]))

    # ---- safety scan: nothing local or personal may be published ----------------------------------------
    bad = []
    for dp, _, fs in os.walk(s.out):
        for fn in fs:
            if fn.endswith((".png", ".woff2")):
                continue
            t = open(os.path.join(dp, fn), errors="ignore").read()
            for pat in (r"/Users/", r"@gmail", r"haziqinfinity", pw):
                if re.search(re.escape(pat) if pat == pw else pat, t):
                    bad.append((os.path.relpath(os.path.join(dp, fn), s.out), pat if pat != pw else "<admin password>"))
    print(f"wrote {s.count} data files to {s.out}")
    if s.missing:
        print("missing:", *s.missing, sep="\n  ")
    if bad:
        print("REFUSING: sensitive-looking content found:", bad)
        sys.exit(1)


if __name__ == "__main__":
    main()
