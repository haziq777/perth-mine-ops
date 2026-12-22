"""HTTP layer for the two services: Ops API + dashboard, and the simulated ERP."""
import json
import mimetypes
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import export

STATIC = Path(__file__).resolve().parent.parent / "static"


class Base(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, status, ctype, data, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                return None
            return json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, UnicodeDecodeError):
            return None

    def _guard(self, fn):
        try:
            fn()
        except OSError:
            raise
        except Exception:
            self.send_json(500, {"error": "internal server error"})

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key")
        self.end_headers()


def ops_handler(ops):
    class Handler(Base):
        def _get(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            p = u.path
            if p == "/health":
                return self.send_json(200, {"status": "ok"})
            if p == "/api/fleet":
                return self.send_json(200, {"fleet": ops.fleet()})
            if p == "/api/alerts":
                return self.send_json(200, {"alerts": ops.alerts(open_only=q.get("status", ["all"])[0] == "open")})
            if p == "/api/work-orders":
                wos = ops.work_orders()
                if wos is None:
                    return self.send_json(502, {"error": "ERP unreachable"})
                return self.send_json(200, {"work_orders": wos})
            if p == "/api/stats":
                return self.send_json(200, ops.stats())
            if p == "/api/history":
                eid = q.get("equipment_id", [""])[0]
                try:
                    minutes = max(1, min(1440, int(q.get("minutes", ["30"])[0])))
                except ValueError:
                    return self.send_json(400, {"error": "minutes must be an integer"})
                return self.send_json(200, {"equipment_id": eid, "readings": ops.history(eid, minutes)})
            if p == "/api/rejected":
                return self.send_json(200, {"rejected": ops.rejected()})
            if p == "/events":
                return self.stream()
            if p == "/export":
                return self.send_json(200, {"tables": sorted(export.build(ops))})
            if p.startswith("/export/") and p.endswith(".csv"):
                name = p[len("/export/"):-4]
                tables = export.build(ops)
                if name not in tables:
                    return self.send_json(404, {"error": "unknown table"})
                cols, rows = tables[name]
                return self.send_bytes(200, "text/csv; charset=utf-8", export.to_csv(cols, rows).encode(),
                                       {"Content-Disposition": f'attachment; filename="{name}.csv"'})
            return self.static(p)

        def static(self, path):
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC not in f.parents or not f.is_file():
                return self.send_json(404, {"error": "not found"})
            self.send_bytes(200, mimetypes.guess_type(f.name)[0] or "text/plain", f.read_bytes())

        def stream(self):
            q = ops.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        msg = "data: " + json.dumps(q.get(timeout=15)) + "\n\n"
                    except queue.Empty:
                        msg = ": keepalive\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                ops.unsubscribe(q)

        def _post(self):
            p = urlparse(self.path).path
            body = self.read_json()
            if body is None:
                return self.send_json(400, {"error": "invalid JSON body"})
            if p == "/telemetry":
                status, resp = ops.ingest(body)
                return self.send_json(status, resp)
            if p.startswith("/api/work-orders/") and p.endswith("/complete"):
                status, resp = ops.complete_work_order(p.split("/")[3])
                return self.send_json(status, resp)
            if p == "/api/sim/fault":
                if not ops.sim:
                    return self.send_json(503, {"error": "simulator not running"})
                eid, kind = body.get("equipment_id"), body.get("kind")
                if not ops.sim.set_fault(eid, kind):
                    return self.send_json(400, {"error": "unknown equipment or fault kind"})
                return self.send_json(200, {"equipment_id": eid, "fault": kind})
            return self.send_json(404, {"error": "not found"})

    return Handler


def erp_handler(erp):
    class Handler(Base):
        def _check_key(self):
            if not erp.authorised(self.headers):
                self.send_json(401, {"error": "missing or invalid X-API-Key"})
                return False
            return True

        def _path(self):
            p = urlparse(self.path).path
            return p[3:] if p.startswith("/v1/") else p

        def _get(self):
            p = self._path()
            if p == "/health":
                return self.send_json(200, {"status": "ok", "service": "simulated ERP"})
            if p == "/":
                return self.send_json(200, {
                    "service": "Simulated ERP / maintenance system (synthetic)",
                    "note": "API only. Requests need an X-API-Key header.",
                    "endpoints": ["GET /assets", "GET /work-orders", "POST /work-orders",
                                  "POST /work-orders/{id}/complete", "GET /health"]})
            if not self._check_key():
                return
            if p == "/work-orders":
                return self.send_json(200, {"work_orders": erp.list_work_orders()})
            if p == "/assets":
                return self.send_json(200, {"assets": erp.list_assets()})
            return self.send_json(404, {"error": "not found"})

        def _post(self):
            if not self._check_key():
                return
            p = self._path()
            body = self.read_json()
            if body is None:
                return self.send_json(400, {"error": "invalid JSON body"})
            if p == "/work-orders":
                status, resp = erp.create_work_order(body, self.headers.get("X-Correlation-ID"))
                return self.send_json(status, resp)
            if p.startswith("/work-orders/") and p.endswith("/acknowledge"):
                status, resp = erp.acknowledge(p.split("/")[2])
                return self.send_json(status, resp)
            if p.startswith("/work-orders/") and p.endswith("/complete"):
                b = body if isinstance(body, dict) else {}
                status, resp = erp.complete(p.split("/")[2], b.get("completed_at"), b.get("labour_hours"), b.get("material_cost"))
                return self.send_json(status, resp)
            return self.send_json(404, {"error": "not found"})

    return Handler


def start(handler, port, host="127.0.0.1"):
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv
