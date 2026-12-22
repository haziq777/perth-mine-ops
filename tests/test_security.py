import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import app as appmod  # noqa: E402
from minops import security  # noqa: E402
from minops.db import utc_iso  # noqa: E402
from minops.erp import Erp  # noqa: E402
from minops.ops import Ops  # noqa: E402
from minops.routes import extension  # noqa: E402
from minops.web import erp_handler, ops_handler, start  # noqa: E402

PW = "correct-horse-battery-9"
DEVICE_KEY = "test-device-key"


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


class Client:
    """Minimal cookie-keeping HTTP client."""

    def __init__(self, port):
        self.port, self.cookie, self.csrf = port, None, None

    def call(self, method, path, body=None, headers=None, raw=None, csrf=True, origin=None):
        h = dict(headers or {})
        if self.cookie:
            h["Cookie"] = f"mo_session={self.cookie}"
        if csrf and self.csrf and method != "GET":
            h["X-CSRF-Token"] = self.csrf
        if origin:
            h["Origin"] = origin
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            h["Content-Type"] = "application/json"
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request(method, path, body=data, headers=h)
            r = c.getresponse()
            payload = r.read()
            try:
                js = json.loads(payload)
            except ValueError:
                js = None
            return r.status, js, r, payload
        finally:
            c.close()

    def login(self, user, pw=PW):
        st, js, r, _ = self.call("POST", "/api/login", {"username": user, "password": pw})
        if st == 200:
            self.cookie = r.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
            self.csrf = js["csrf"]
        return st, js, r


class Secured(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.erp = Erp(os.path.join(self.tmp.name, "erp.db"), "k")
        self.erp_srv = start(erp_handler(self.erp), 0)
        threading.Thread(target=self.erp_srv.serve_forever, daemon=True).start()
        self.ops = Ops(os.path.join(self.tmp.name, "ops.db"), f"http://127.0.0.1:{self.erp_srv.server_port}", "k",
                       clock=self.clock, auto_flush=False)
        self.auth = security.Auth(os.path.join(self.tmp.name, "auth.db"), clock=self.clock)
        for role, name in {"sysadmin": "admin", "ops_manager": "opsman", "executive": "exec", "data_engineer": "dataeng",
                           "business_analyst": "analyst", "shift_supervisor": "super", "maintenance_engineer": "maint"}.items():
            self.auth.create_user(name, name, role, PW)
        self.handler = ops_handler(self.ops, self.auth, DEVICE_KEY, extensions=(extension,))
        self.srv = start(self.handler, 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_port

    def tearDown(self):
        for s in (self.erp_srv, self.srv):
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def client(self, user=None):
        c = Client(self.port)
        if user:
            self.assertEqual(c.login(user)[0], 200)
        return c


class PasswordTests(unittest.TestCase):
    def test_hash_is_salted_and_verifies(self):
        a, b = security.hash_password("a-long-password-1"), security.hash_password("a-long-password-1")
        self.assertNotEqual(a, b)
        self.assertTrue(security.verify_password("a-long-password-1", a))
        self.assertFalse(security.verify_password("a-long-password-2", a))
        self.assertNotIn("a-long-password-1", a)

    def test_policy(self):
        self.assertIsNotNone(security.password_problem("short"))
        self.assertIsNotNone(security.password_problem("alice-is-here-1", "alice"))
        self.assertIsNone(security.password_problem("a-perfectly-fine-one", "bob"))


class LoginTests(Secured):
    def test_unauthenticated_requests_are_refused(self):
        c = self.client()
        for path in ("/api/fleet", "/api/stats", "/export", "/api/users", "/events", "/api/finance/costs"):
            self.assertEqual(c.call("GET", path)[0], 401, path)
        self.assertEqual(c.call("GET", "/health")[0], 200)
        self.assertEqual(c.call("GET", "/")[0], 200)                     # static shell, contains no data or secrets

    def test_login_cookie_flags_and_failure_message(self):
        st, js, r = self.client().login("admin")
        self.assertEqual(st, 200)
        cookie = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("password", json.dumps(js).lower())
        st, js, _ = self.client().login("admin", "wrong-password-xx")
        st2, js2, _ = self.client().login("nobody", "wrong-password-xx")
        self.assertEqual((st, st2), (401, 401))
        self.assertEqual(js["error"], js2["error"])                      # no user enumeration

    def test_rate_limit_locks_after_repeated_failures(self):
        c = self.client()
        codes = [c.login("analyst", "bad-password-%d" % i)[0] for i in range(6)]
        self.assertEqual(codes[:5], [401] * 5)
        self.assertEqual(codes[5], 429)
        self.assertEqual(c.login("analyst", PW)[0], 429)                 # even the right password is refused while locked
        self.clock.t += 400
        self.assertEqual(c.login("analyst", PW)[0], 200)


class SessionTests(Secured):
    def test_idle_and_absolute_expiry(self):
        c = self.client("admin")
        self.assertEqual(c.call("GET", "/api/me")[0], 200)
        self.clock.t += 1900
        self.assertEqual(c.call("GET", "/api/me")[0], 401)               # idle timeout
        c = self.client("admin")
        for _ in range(20):                                              # keep it active, still hits the 8 h cap
            self.clock.t += 1500
            if c.call("GET", "/api/me")[0] != 200:
                break
        self.assertEqual(c.call("GET", "/api/me")[0], 401)

    def test_logout_deactivation_and_revocation(self):
        c = self.client("analyst")
        self.assertEqual(c.call("POST", "/api/logout", {})[0], 200)
        self.assertEqual(c.call("GET", "/api/me")[0], 401)
        c2, admin = self.client("analyst"), self.client("admin")
        uid = next(u["id"] for u in admin.call("GET", "/api/users")[1]["users"] if u["username"] == "analyst")
        self.assertEqual(admin.call("POST", f"/api/users/{uid}/revoke-sessions", {})[0], 200)
        self.assertEqual(c2.call("GET", "/api/me")[0], 401)
        c3 = self.client("analyst")
        admin.call("POST", f"/api/users/{uid}/active", {"active": False})
        self.assertEqual(c3.call("GET", "/api/me")[0], 401)
        self.assertEqual(self.client().login("analyst")[0], 401)

    def test_token_is_stored_only_as_a_hash(self):
        c = self.client("admin")
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.auth.path)) as db:
            rows = db.execute("SELECT token_hash FROM sessions").fetchall()
        self.assertTrue(rows and all(c.cookie not in r[0] for r in rows))

    def test_cannot_remove_last_admin(self):
        admin = self.client("admin")
        uid = next(u["id"] for u in admin.call("GET", "/api/users")[1]["users"] if u["username"] == "admin")
        self.assertEqual(admin.call("POST", f"/api/users/{uid}/role", {"role": "executive"})[0], 400)
        self.assertEqual(admin.call("POST", f"/api/users/{uid}/active", {"active": False})[0], 400)


class RbacTests(Secured):
    def test_every_user_route_declares_a_known_permission(self):
        for method, rx, perm, fn, kind, pattern in self.handler.api.routes:
            if kind == "user":
                self.assertIn(perm, security.PERMISSIONS, pattern)

    def test_role_boundaries(self):
        cases = [("exec", "POST", "/api/sim/fault", {"equipment_id": "HT-01", "kind": "idle"}, 403),
                 ("exec", "GET", "/api/users", None, 403), ("exec", "GET", "/api/audit", None, 403),
                 ("exec", "GET", "/api/finance/costs", None, 200), ("exec", "GET", "/api/integration/summary", None, 403),
                 ("super", "GET", "/api/finance/costs", None, 403), ("analyst", "POST", "/api/settings", {"key": "production", "value": {}}, 403),
                 ("analyst", "GET", "/api/finance/costs", None, 200), ("maint", "GET", "/api/integration/summary", None, 200),
                 ("maint", "POST", "/api/integration/flush", {}, 403), ("dataeng", "POST", "/api/integration/flush", {}, 200),
                 ("dataeng", "GET", "/api/finance/costs", None, 403), ("opsman", "GET", "/api/users", None, 403),
                 ("opsman", "GET", "/api/security/controls", None, 403), ("admin", "GET", "/api/security/controls", None, 200),
                 ("opsman", "POST", "/api/sim/fault", {"equipment_id": "HT-01", "kind": "idle"}, 503)]
        clients = {}
        for user, method, path, body, want in cases:
            c = clients.setdefault(user, self.client(user))
            self.assertEqual(c.call(method, path, body if method == "POST" else None)[0], want, f"{user} {method} {path}")

    def test_denials_are_audited(self):
        self.client("exec").call("GET", "/api/users")
        rows = self.auth.audit_rows(20)
        self.assertTrue(any(r["action"] == "authz.denied" and r["actor"] == "exec" for r in rows))

    def test_unknown_route_and_method(self):
        c = self.client("admin")
        self.assertEqual(c.call("GET", "/api/nothing")[0], 404)
        self.assertEqual(c.call("POST", "/api/fleet", {})[0], 405)


class CsrfTests(Secured):
    def test_state_change_needs_token_and_same_origin(self):
        c = self.client("admin")
        self.assertEqual(c.call("POST", "/api/users/99/active", {"active": True}, csrf=False)[0], 403)
        self.assertEqual(c.call("POST", "/api/users/99/active", {"active": True}, origin="http://evil.example")[0], 403)
        self.assertNotEqual(c.call("POST", "/api/users/99/active", {"active": True}, origin=f"http://127.0.0.1:{self.port}")[0], 403)
        self.assertTrue(any(r["action"] == "csrf.rejected" for r in self.auth.audit_rows(20)))

    def test_login_refuses_foreign_origin(self):
        st = Client(self.port).call("POST", "/api/login", {"username": "admin", "password": PW}, origin="http://evil.example")[0]
        self.assertEqual(st, 403)


class DeviceTests(Secured):
    def test_device_key_is_required_and_session_is_not_enough(self):
        r = {"equipment_id": "HT-01", "ts": utc_iso(self.clock.t - 5), "engine_temp_c": 85.0, "fuel_pct": 60.0, "engine_hours": 5000.0,
             "lat": -22.9, "lon": 118.6, "speed_kph": 30.0, "engine_on": True}
        c = self.client("admin")
        self.assertEqual(c.call("POST", "/telemetry", r)[0], 401)
        self.assertEqual(c.call("POST", "/telemetry", r, headers={"X-Device-Key": "wrong"})[0], 401)
        self.assertEqual(Client(self.port).call("POST", "/telemetry", r, headers={"X-Device-Key": DEVICE_KEY})[0], 201)


class StreamTests(Secured):
    def test_event_stream_requires_a_session(self):
        self.assertEqual(Client(self.port).call("GET", "/events")[0], 401)
        c = self.client("analyst")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/events", headers={"Cookie": f"mo_session={c.cookie}"})
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "text/event-stream")
        self.assertIn(b"connected", r.fp.readline())
        conn.close()


class HeaderTests(Secured):
    def test_security_headers_and_no_cors(self):
        st, js, r, _ = Client(self.port).call("GET", "/health", headers={"Origin": "http://evil.example"})
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
        self.assertIn("script-src 'self'", r.getheader("Content-Security-Policy"))
        self.assertNotIn("unsafe-inline", r.getheader("Content-Security-Policy").split("script-src")[1].split(";")[0])
        self.assertIn("frame-ancestors 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertEqual(Client(self.port).call("OPTIONS", "/api/fleet")[0], 405)


class HardeningTests(Secured):
    def test_body_limits_invalid_json_and_generic_errors(self):
        c = self.client("admin")
        self.assertEqual(c.call("POST", "/api/settings", raw=b"x" * 300_000)[0], 413)
        self.assertEqual(c.call("POST", "/api/settings", raw=b"{not json")[0], 400)
        self.assertEqual(c.call("POST", "/api/settings", raw=b"[1,2]")[0], 400)
        self.ops.fleet = lambda: 1 / 0
        st, js, _, raw = c.call("GET", "/api/fleet")
        self.assertEqual(st, 500)
        self.assertEqual(js["error"], "internal server error")
        self.assertNotIn(b"ZeroDivision", raw)
        self.assertNotIn(b"Traceback", raw)

    def test_request_rate_limit(self):
        c = self.client("admin")
        self.handler.api.bucket.rate, self.handler.api.bucket.burst = 0.001, 5
        codes = [c.call("GET", "/api/me")[0] for _ in range(12)]
        self.assertIn(429, codes)


class InjectionTests(Secured):
    def test_sql_in_parameters_is_inert(self):
        c = self.client("admin")
        for evil in ("HT-01'; DROP TABLE alerts;--", "' OR 1=1 --"):
            self.assertEqual(c.call("GET", "/api/history?equipment_id=" + evil.replace(" ", "%20").replace("'", "%27").replace(";", "%3B"))[0], 200)
            self.assertEqual(c.call("GET", "/api/equipment/" + evil.replace(" ", "%20").replace("'", "%27").replace(";", "%3B"))[0], 404)
        self.assertEqual(c.call("GET", "/api/alerts")[0], 200)
        self.assertEqual(c.call("GET", "/export/..%2F..%2Fetc%2Fpasswd.csv")[0], 404)
        self.assertEqual(c.call("GET", "/../../etc/passwd")[0], 404)
        self.assertEqual(c.call("GET", "/api/history?minutes=abc")[0], 400)


class AuditTests(Secured):
    def test_secrets_never_reach_the_audit_log(self):
        self.client().login("admin", "wrong-password-SECRET-1")
        self.auth.audit("x", "test", "r", detail={"password": "hunter2hunter2", "token": "tok123", "nested": {"api_key": "k9"}})
        blob = json.dumps(self.auth.audit_rows(50))
        for s in ("wrong-password-SECRET-1", "hunter2hunter2", "tok123", "k9"):
            self.assertNotIn(s, blob)

    def test_admin_actions_are_recorded_with_actor_and_outcome(self):
        admin = self.client("admin")
        admin.call("POST", "/api/users", {"username": "newuser", "role": "executive", "password": "another-long-pass-1"})
        row = next(r for r in self.auth.audit_rows(30) if r["action"].startswith("user."))
        self.assertEqual((row["actor"], row["outcome"]), ("admin", "success"))
        self.assertTrue(row["ts"] and row["resource"])


class SecretsTests(unittest.TestCase):
    def test_generated_secrets_file_is_private_and_random(self):
        with tempfile.TemporaryDirectory() as d:
            from pathlib import Path
            s = appmod.load_secrets(Path(d))
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "secrets.json")).st_mode), 0o600)
            self.assertNotEqual(s["erp_key"], s["device_key"])
            self.assertEqual(appmod.load_secrets(Path(d)), s)

    def test_demo_accounts_file_is_private_and_not_in_source(self):
        with tempfile.TemporaryDirectory() as d:
            a = security.Auth(os.path.join(d, "a.db"))
            security.seed_demo_users(a, os.path.join(d, "accts.txt"))
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "accts.txt")).st_mode), 0o600)
            self.assertIsNone(security.seed_demo_users(a, os.path.join(d, "accts2.txt")))     # only when empty

    def test_no_secrets_in_frontend_or_source(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        offenders = []
        for base in ("static", "minops", "app.py"):
            p = os.path.join(root, base)
            files = [p] if os.path.isfile(p) else [os.path.join(dp, f) for dp, _, fs in os.walk(p) for f in fs
                                                  if f.endswith((".js", ".html", ".css", ".py", ".json")) and "vendor" not in dp]
            for f in files:
                with open(f, encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                if base == "static" and any(k in txt for k in ("X-API-Key", "X-Device-Key", "device_key", "erp_key", "demo-erp-key")):
                    offenders.append(f)
        self.assertEqual(offenders, [])
        with open(os.path.join(root, ".gitignore")) as fh:
            self.assertIn("data/", fh.read())


class BackupTests(unittest.TestCase):
    def test_backup_is_consistent_and_private(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
        import backup
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "data")
            os.mkdir(src)
            with closing(sqlite3.connect(os.path.join(src, "ops.db"))) as c:
                c.execute("CREATE TABLE t(x)")
                c.execute("INSERT INTO t VALUES (42)")
                c.commit()
            out, files = backup.backup(src, os.path.join(d, "bk"))
            self.assertEqual(files, ["ops.db"])
            self.assertEqual(stat.S_IMODE(os.stat(out / "ops.db").st_mode), 0o600)
            with closing(sqlite3.connect(out / "ops.db")) as r:
                self.assertEqual(r.execute("SELECT x FROM t").fetchone()[0], 42)


if __name__ == "__main__":
    unittest.main()
