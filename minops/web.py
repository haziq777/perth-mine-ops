"""HTTP layer for the two services: Ops API + dashboard, and the simulated ERP.

Every Ops API route is declared in one table with the permission it needs. A route that is not in the table
does not exist, and a user route without a permission cannot be declared (deny by default). Authentication uses
a session cookie (HttpOnly, SameSite=Strict). State-changing requests also need the CSRF token and a same-origin
Origin header. Device ingestion (/telemetry, /production) uses a separate device key, not a user session.

`auth=None` keeps the original open mode, used only by unit tests that predate authentication.
"""
import collections
import hmac
import json
import mimetypes
import queue
import re
import sys
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import export
from .security import LEGACY_OPEN, ROLES, TokenBucket, parse_cookie

STATIC = Path(__file__).resolve().parent.parent / "static"
MAX_BODY = 256 * 1024
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob: https://*.tile.openstreetmap.org https://server.arcgisonline.com; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SEC_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class Reply:
    """A non-JSON response a route handler can return."""

    def __init__(self, status, ctype, data, headers=None):
        self.status, self.ctype, self.data, self.headers = status, ctype, data, headers or {}


class Ctx:
    def __init__(self, handler, params, query, body, principal):
        self.h, self.params, self.q, self.body, self.principal = handler, params, query, body, principal

    def arg(self, name, default=None):
        return self.q.get(name, [default])[0]

    def int_arg(self, name, default, lo, hi):
        try:
            return max(lo, min(hi, int(self.arg(name, default))))
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer")

    @property
    def ip(self):
        return self.h.client_address[0]


class Metrics:
    """Rolling request metrics for the API Monitoring page: real measurements, bounded memory."""

    def __init__(self):
        self.started = time.time()
        self.lat = collections.defaultdict(lambda: collections.deque(maxlen=500))
        self.status = collections.Counter()
        self.mu = threading.Lock()
        self.total = 0

    def record(self, key, status, ms):
        with self.mu:
            self.lat[key].append(ms)
            self.status[f"{status // 100}xx"] += 1
            self.total += 1

    @staticmethod
    def _pct(vals, p):
        v = sorted(vals)
        return round(v[min(len(v) - 1, int(p * len(v)))], 2) if v else None

    def snapshot(self):
        with self.mu:
            routes = [{"route": k, "count": len(v), "p50_ms": self._pct(v, .5), "p95_ms": self._pct(v, .95),
                       "max_ms": round(max(v), 2)} for k, v in self.lat.items() if v]
            return {"uptime_s": round(time.time() - self.started), "requests": self.total,
                    "status": dict(self.status), "routes": sorted(routes, key=lambda r: -r["count"])[:40]}


class Api:
    """Route registry. Extensions (analytics, finance, ...) add routes with `route()`."""

    def __init__(self, ops, auth=None, device_key=None, extensions=(), cors_origin=None):
        self.ops, self.auth, self.device_key, self.cors_origin = ops, auth, device_key, cors_origin
        self.routes = []
        self.metrics = Metrics()
        self.bucket = TokenBucket(rate_per_s=40, burst=200)
        self.device_bucket = TokenBucket(rate_per_s=200, burst=1000)
        _core_routes(self)
        for ext in extensions:
            ext(self)

    def route(self, method, pattern, perm, fn, kind="user"):
        """kind: user (session + permission), device (device key), public (no auth)."""
        if kind == "user" and not perm:
            raise ValueError("every user route needs a permission")
        rx = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")
        self.routes.append((method, rx, perm, fn, kind, pattern))

    def match(self, method, path):
        path_known = False
        for m, rx, perm, fn, kind, pattern in self.routes:
            mt = rx.match(path)
            if mt:
                if m == method:
                    return perm, fn, kind, mt.groupdict(), pattern
                path_known = True
        return None, None, "405" if path_known else "404", {}, path


def _bad(msg, code="bad_request"):
    return 400, {"error": msg, "code": code}


def _me(p):
    return {"username": p.username, "display_name": p.display_name, "role": p.role,
            "role_label": ROLES.get(p.role, (p.role,))[0], "permissions": sorted(p.perms), "csrf": p.csrf}


def _audit(c, action, resource, outcome="success", detail=None):
    auth = c.h.api.auth
    if auth:
        auth.audit(c.principal.username, action, resource, outcome, detail, c.principal.role, c.ip)


# --------------------------------------------------------------------------------------------- core routes
def _core_routes(api):
    ops, auth = api.ops, api.auth
    R = api.route

    R("GET", "/health", None, lambda c: (200, {"status": "ok"}), "public")
    R("GET", "/api/fleet", "ops.view", lambda c: (200, {"fleet": ops.fleet()}))
    R("GET", "/api/alerts", "ops.view", lambda c: (200, {"alerts": ops.alerts(
        open_only=c.arg("status", "all") == "open", limit=c.int_arg("limit", 50, 1, 500))}))

    def work_orders(c):
        wos = ops.work_orders(fresh=c.arg("fresh") == "1")
        return (200, {"work_orders": wos}) if wos is not None else (502, {"error": "ERP unreachable", "code": "erp_unreachable"})
    R("GET", "/api/work-orders", "ops.view", work_orders)
    R("GET", "/api/stats", "ops.view", lambda c: (200, ops.stats()))

    def history(c):
        return 200, {"equipment_id": c.arg("equipment_id", ""),
                     "readings": ops.history(c.arg("equipment_id", ""), c.int_arg("minutes", 30, 1, 1440))}
    R("GET", "/api/history", "ops.view", history)
    R("GET", "/api/rejected", "dq.view", lambda c: (200, {"rejected": ops.rejected(
        c.int_arg("limit", 20, 1, 200), c.int_arg("offset", 0, 0, 10 ** 7))}))

    R("GET", "/api/settings", "ops.view", lambda c: (200, {"settings": ops.settings()}))

    def settings_set(c):
        key = c.body.get("key")
        try:
            ops.set_setting(key, c.body.get("value"), c.principal.username)
        except (KeyError, ValueError, TypeError) as e:
            return _bad(str(e))
        _audit(c, "settings.update", f"setting:{key}", detail={"key": key})
        return 200, {"settings": ops.settings()}
    R("POST", "/api/settings", "settings.edit", settings_set)

    def complete(c):
        status, resp = ops.complete_work_order(c.params["id"], c.body.get("labour_hours"), c.body.get("material_cost"))
        _audit(c, "workorder.complete", f"wo:{c.params['id']}", "success" if status == 200 else "failure")
        return status, resp
    R("POST", "/api/work-orders/{id}/complete", "workorders.manage", complete)

    def acknowledge(c):
        status, resp = ops.acknowledge_work_order(c.params["id"])
        _audit(c, "workorder.acknowledge", f"wo:{c.params['id']}", "success" if status == 200 else "failure")
        return status, resp
    R("POST", "/api/work-orders/{id}/acknowledge", "workorders.manage", acknowledge)

    def fault(c):
        if not ops.sim:
            return 503, {"error": "simulator not running", "code": "no_simulator"}
        eid, kind = c.body.get("equipment_id"), c.body.get("kind")
        if not ops.sim.set_fault(eid, kind):
            return _bad("unknown equipment or fault kind")
        _audit(c, "simulation.fault", f"equipment:{eid}", detail={"kind": kind})
        return 200, {"equipment_id": eid, "fault": kind}
    R("POST", "/api/sim/fault", "simulation.run", fault)

    def erp_mode(c):
        mode = c.body.get("mode")
        if mode not in ("normal", "down", "lose_response"):
            return _bad("mode must be normal, down or lose_response")
        try:
            status, resp = ops._erp("POST", "/v1/admin/chaos", {"mode": mode})
        except OSError:
            return 502, {"error": "ERP unreachable", "code": "erp_unreachable"}
        _audit(c, "simulation.erp_mode", "erp", detail={"mode": mode})
        return status, resp
    R("POST", "/api/sim/erp", "simulation.run", erp_mode)

    # device ingestion: a device key, never a browser session
    R("POST", "/telemetry", None, lambda c: ops.ingest(c.body), "device")
    R("POST", "/production", None, lambda c: ops.ingest_cycle(c.body), "device")

    # exports
    def since_arg(c):
        v = c.arg("since")
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", v):
            raise ValueError("since must look like 2026-01-31T00:00:00Z")
        return v

    def export_index(c):
        tables = export.build(ops, since_arg(c))
        return 200, {"tables": {k: {"rows": len(v[1]), "columns": v[0]} for k, v in sorted(tables.items())},
                     "incremental_since": since_arg(c), "reconciliation": [dict(zip(tables["export_reconciliation"][0], r))
                                                                         for r in tables["export_reconciliation"][1]]}
    R("GET", "/export", "export.view", export_index)

    def export_csv(c):
        tables = export.build(ops, since_arg(c))
        name = c.params["name"]
        if name not in tables:
            return 404, {"error": "unknown table", "code": "not_found"}
        cols, rows = tables[name]
        return Reply(200, "text/csv; charset=utf-8", export.to_csv(cols, rows).encode(),
                     {"Content-Disposition": f'attachment; filename="{name}.csv"'})
    R("GET", "/export/{name}.csv", "export.view", export_csv)

    # integration
    R("GET", "/api/integration/summary", "integration.view", lambda c: (200, ops.integration_summary()))
    R("GET", "/api/integration/events", "integration.view", lambda c: (200, {"events": ops.integration_events(
        c.arg("correlation_id"), c.int_arg("limit", 200, 1, 500))}))
    R("GET", "/api/integration/outbox", "integration.view", lambda c: (200, {"outbox": ops.outbox_rows(
        c.arg("status"), c.int_arg("limit", 100, 1, 500))}))
    def reconcile(c):
        r = ops.reconcile()
        return (200, r) if r is not None else (502, {"error": "ERP unreachable, cannot reconcile", "code": "erp_unreachable"})
    R("GET", "/api/integration/reconcile", "integration.view", reconcile)

    def replay(c):
        try:
            sent = ops.replay_dead_letter(int(c.params["id"]), c.principal.username)
        except LookupError:
            return 404, {"error": "integration event not found", "code": "not_found"}
        except ValueError as e:
            return _bad(str(e))
        _audit(c, "integration.replay", f"outbox:{c.params['id']}")
        return 200, {"replayed": True, "delivered_now": sent}
    R("POST", "/api/integration/outbox/{id}/replay", "integration.replay", replay)
    R("POST", "/api/integration/flush", "integration.replay", lambda c: (200, {"result": ops.flush_outbox()}))

    R("GET", "/api/monitor", "monitor.view", lambda c: (200, {
        "api": api.metrics.snapshot(), "stats": ops.stats(), "subscribers": ops.subscriber_count()}))

    if not auth:
        return

    def login(c):
        try:
            token, p = auth.login(c.body.get("username"), c.body.get("password"), c.ip, c.h.headers.get("User-Agent", ""))
        except PermissionError as e:
            msg, wait = (tuple(e.args) + (0,))[:2]
            return Reply(429 if wait else 401, "application/json",
                         json.dumps({"error": msg, "code": "rate_limited" if wait else "invalid_credentials",
                                     "retry_after_s": wait}).encode(), {"Retry-After": str(wait)} if wait else {})
        return Reply(200, "application/json", json.dumps(_me(p)).encode(), {"Set-Cookie": auth.session_cookie(token)})
    R("POST", "/api/login", None, login, "public")

    def logout(c):
        auth.logout(c.principal, c.ip)
        return Reply(200, "application/json", b'{"ok":true}', {"Set-Cookie": auth.session_cookie("", clear=True)})
    R("POST", "/api/logout", "ops.view", logout)
    R("GET", "/api/me", "ops.view", lambda c: (200, _me(c.principal)))

    def pw_change(c):
        try:
            auth.change_password(c.principal, c.body.get("current"), c.body.get("new"), c.ip)
        except (ValueError, PermissionError) as e:
            return _bad(str(e.args[0]))
        return Reply(200, "application/json", b'{"ok":true}', {"Set-Cookie": auth.session_cookie("", clear=True)})
    R("POST", "/api/me/password", "ops.view", pw_change)

    R("GET", "/api/users", "users.manage", lambda c: (200, {"users": auth.users(), "roles": {k: v[0] for k, v in ROLES.items()}}))

    def admin(fn):
        def h(c):
            try:
                return fn(c)
            except ValueError as e:
                return _bad(str(e))
            except LookupError:
                return 404, {"error": "user not found", "code": "not_found"}
        return h
    R("POST", "/api/users", "users.manage", admin(lambda c: (auth.create_user(
        c.body.get("username"), c.body.get("display_name") or c.body.get("username"), c.body.get("role"),
        c.body.get("password"), c.principal.username, c.ip), (201, {"users": auth.users()}))[1]))
    R("POST", "/api/users/{id}/role", "users.manage", admin(lambda c: (auth.set_role(
        int(c.params["id"]), c.body.get("role"), c.principal.username, c.ip), (200, {"users": auth.users()}))[1]))
    R("POST", "/api/users/{id}/active", "users.manage", admin(lambda c: (auth.set_active(
        int(c.params["id"]), bool(c.body.get("active")), c.principal.username, c.ip), (200, {"users": auth.users()}))[1]))
    R("POST", "/api/users/{id}/reset-password", "users.manage", admin(lambda c: (
        200, {"one_time_password": auth.reset_password(int(c.params["id"]), c.principal.username, c.ip)})))
    R("POST", "/api/users/{id}/revoke-sessions", "users.manage", admin(lambda c: (
        200, {"revoked": auth.revoke_sessions(int(c.params["id"]), c.principal.username, c.ip)})))
    R("GET", "/api/audit", "audit.view", lambda c: (200, {"audit": auth.audit_rows(
        c.int_arg("limit", 100, 1, 500), c.int_arg("offset", 0, 0, 10 ** 7), c.arg("action"), c.arg("actor"))}))


# --------------------------------------------------------------------------------------------- handler
def ops_handler(ops, auth=None, device_key=None, extensions=(), cors_origin=None):
    api = Api(ops, auth, device_key, extensions, cors_origin)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "MineOps"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _headers(self, ctype, length, extra=None, no_store=True):
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            for k, v in SEC_HEADERS.items():
                self.send_header(k, v)
            if no_store:
                self.send_header("Cache-Control", "no-store")
            if api.cors_origin and self.headers.get("Origin") == api.cors_origin:
                self.send_header("Access-Control-Allow-Origin", api.cors_origin)
                self.send_header("Vary", "Origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)

        def send_json(self, status, body, extra=None):
            data = json.dumps(body).encode()
            self.send_response(status)
            self._headers("application/json", len(data), extra)
            self.end_headers()
            self.wfile.write(data)
            self._status = status

        def send_reply(self, r):
            self.send_response(r.status)
            self._headers(r.ctype, len(r.data), r.headers)
            self.end_headers()
            self.wfile.write(r.data)
            self._status = r.status

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_OPTIONS(self):                       # no cross-origin access: preflights are refused
            self.send_json(405, {"error": "method not allowed", "code": "method_not_allowed"})

        def _dispatch(self, method):
            t0, self._status, self.api, self._route_key = time.perf_counter(), 0, api, "static"
            u = urlparse(self.path)
            try:
                self._handle(method, u, u.path)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                rid = uuid.uuid4().hex[:8]
                print(f"[error {rid}] {method} {u.path}\n{traceback.format_exc()}", file=sys.stderr)
                try:
                    self.send_json(500, {"error": "internal server error", "code": "internal", "request_id": rid})
                except OSError:
                    pass
            finally:
                if self._status and u.path != "/events":
                    api.metrics.record(self._route_key, self._status, (time.perf_counter() - t0) * 1000)

        def _principal(self):
            if auth is None:
                return LEGACY_OPEN
            return auth.authenticate(parse_cookie(self.headers.get("Cookie")))

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host", "")
            return origin in (f"http://{host}", f"https://{host}") or origin == api.cors_origin

        def _limited(self, key, bucket):
            ok, wait = bucket.allow(key)
            if not ok:
                self.send_json(429, {"error": "rate limited", "code": "rate_limited"}, {"Retry-After": str(int(wait) + 1)})
            return not ok

        def _handle(self, method, u, path):
            if path == "/events" and method == "GET":
                return self._stream()
            perm, fn, kind, params, pattern = api.match(method, path)
            if fn is None:
                if kind == "405":
                    return self.send_json(405, {"error": "method not allowed", "code": "method_not_allowed"})
                if method == "GET":
                    return self._static(path)
                return self.send_json(404, {"error": "not found", "code": "not_found"})
            self._route_key = f"{method} {pattern}"
            ip, principal = self.client_address[0], None
            if kind == "device":
                if device_key is not None and not hmac.compare_digest(self.headers.get("X-Device-Key", ""), device_key):
                    if auth:
                        auth.audit("device", "auth.device", path, "failure", ip=ip)
                    return self.send_json(401, {"error": "invalid device key", "code": "unauthorised"})
                if self._limited("device:" + ip, api.device_bucket):
                    return
            elif kind == "public":
                if self._limited("ip:" + ip, api.bucket):
                    return
                if method != "GET" and not self._origin_ok():
                    return self.send_json(403, {"error": "cross-origin request refused", "code": "forbidden"})
            else:
                principal = self._principal()
                if principal is None:
                    return self.send_json(401, {"error": "authentication required", "code": "unauthorised"})
                if not principal.can(perm):
                    if auth:
                        auth.audit(principal.username, "authz.denied", f"{method} {path}", "denied",
                                   detail={"needs": perm}, role=principal.role, ip=ip)
                    return self.send_json(403, {"error": "you do not have permission for this action", "code": "forbidden"})
                if self._limited(f"user:{principal.user_id}", api.bucket):
                    return
                if method != "GET" and principal.kind != "legacy":
                    if not self._origin_ok() or self.headers.get("X-CSRF-Token", "") != principal.csrf:
                        auth.audit(principal.username, "csrf.rejected", f"{method} {path}", "denied", role=principal.role, ip=ip)
                        return self.send_json(403, {"error": "CSRF check failed", "code": "csrf"})
            body = {}
            if method == "POST":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self.send_json(400, {"error": "bad Content-Length", "code": "bad_request"})
                if n > MAX_BODY:
                    self.close_connection = True
                    return self.send_json(413, {"error": "request body too large", "code": "too_large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except (ValueError, UnicodeDecodeError):
                    return self.send_json(400, {"error": "invalid JSON body", "code": "invalid_json"})
                if not isinstance(body, dict):
                    return self.send_json(400, {"error": "JSON body must be an object", "code": "invalid_json"})
            try:
                result = fn(Ctx(self, params, parse_qs(u.query), body, principal))
            except ValueError as e:
                return self.send_json(400, {"error": str(e), "code": "bad_request"})
            if isinstance(result, Reply):
                return self.send_reply(result)
            self.send_json(*result)

        def _static(self, path):
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC not in f.parents or not f.is_file():
                return self.send_json(404, {"error": "not found", "code": "not_found"})
            data = f.read_bytes()
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".js":
                ctype = "text/javascript"
            if ctype.startswith("text/") or ctype == "application/json":
                ctype += "; charset=utf-8"
            self.send_response(200)
            self._headers(ctype, len(data), {"Cache-Control": "no-cache"}, no_store=False)
            self.end_headers()
            self.wfile.write(data)
            self._status = 200

        def _stream(self):
            principal = self._principal()
            if principal is None:
                return self.send_json(401, {"error": "authentication required", "code": "unauthorised"})
            if not principal.can("ops.view"):
                return self.send_json(403, {"error": "you do not have permission for this action", "code": "forbidden"})
            token = parse_cookie(self.headers.get("Cookie"))
            q = ops.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            for k, v in SEC_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            self._status = 200
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = "data: " + json.dumps(q.get(timeout=15)) + "\n\n"
                    except queue.Empty:
                        # a revoked, expired or deactivated session ends its stream at the next keepalive
                        if auth is not None and auth.authenticate(token) is None:
                            self.wfile.write(b"event: session_ended\ndata: {}\n\n")
                            self.wfile.flush()
                            return
                        msg = ": keepalive\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                ops.unsubscribe(q)

    Handler.api = api
    return Handler


# --------------------------------------------------------------------------------------------- ERP service
def erp_handler(erp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        sys_version = ""

        def log_message(self, *a):
            pass

        def send_json(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _path(self):
            p = urlparse(self.path).path
            return p[3:] if p.startswith("/v1/") else p

        def _key_ok(self):
            if not erp.authorised(self.headers):
                self.send_json(401, {"error": {"code": "unauthorised", "message": "missing or invalid X-API-Key"}})
                return False
            return True

        def _down(self):
            if erp.chaos.get("down"):
                self.send_json(503, {"error": {"code": "unavailable", "message": "ERP is down for maintenance"}})
                return True
            return False

        def do_GET(self):
            try:
                self._get()
            except OSError:
                pass
            except Exception:
                self.send_json(500, {"error": {"code": "internal", "message": "internal error"}})

        def do_POST(self):
            try:
                self._post()
            except OSError:
                pass
            except Exception:
                self.send_json(500, {"error": {"code": "internal", "message": "internal error"}})

        def _get(self):
            p = self._path()
            if p == "/health":
                if self._down():
                    return
                return self.send_json(200, {"status": "ok", "service": "simulated ERP"})
            if p == "/":
                return self.send_json(200, {
                    "service": "Simulated ERP / maintenance system (synthetic)", "api_version": "v1",
                    "note": "API only. Requests need an X-API-Key header.",
                    "endpoints": ["GET /v1/assets", "GET /v1/work-orders", "POST /v1/work-orders",
                                  "POST /v1/work-orders/{id}/acknowledge", "POST /v1/work-orders/{id}/complete", "GET /health"]})
            if not self._key_ok() or self._down():
                return
            if p == "/work-orders":
                return self.send_json(200, {"work_orders": erp.list_work_orders()})
            if p == "/assets":
                return self.send_json(200, {"assets": erp.list_assets()})
            return self.send_json(404, {"error": {"code": "not_found", "message": "not found"}})

        def _post(self):
            if not self._key_ok():
                return
            p = self._path()
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if 0 < n <= 1_000_000 else {}
            except (ValueError, UnicodeDecodeError):
                return self.send_json(400, {"error": {"code": "invalid_json", "message": "invalid JSON body"}})
            if not isinstance(body, dict):
                return self.send_json(400, {"error": {"code": "invalid_json", "message": "body must be an object"}})
            if p == "/admin/chaos":                      # scenario control: simulates ERP outages and lost responses
                mode = body.get("mode")
                erp.chaos["down"] = mode == "down"
                erp.chaos["drop_responses"] = 1 if mode == "lose_response" else 0
                return self.send_json(200, {"mode": mode})
            if self._down():
                return
            if p == "/work-orders":
                status, resp = erp.create_work_order(body, self.headers.get("X-Correlation-ID"))
            elif p.startswith("/work-orders/") and p.endswith("/acknowledge"):
                status, resp = erp.acknowledge(p.split("/")[2])
            elif p.startswith("/work-orders/") and p.endswith("/complete"):
                status, resp = erp.complete(p.split("/")[2], body.get("completed_at"), body.get("labour_hours"), body.get("material_cost"))
            else:
                status, resp = 404, {"error": {"code": "not_found", "message": "not found"}}
            if erp.chaos.get("drop_responses") and p.startswith("/work-orders") and status in (200, 201):
                self.close_connection = True            # the ERP did the work, but the answer never reaches the caller
                self.connection.close()
                return
            self.send_json(status, resp)

    return Handler


def start(handler, port, host="127.0.0.1"):
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv
