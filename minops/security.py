"""Authentication, sessions, role-based access control and audit logging.

Design notes (see docs/SECURITY.md for the threat model and controls register):
- Passwords are hashed with scrypt (hashlib, N=2^14 r=8 p=1) with a per-user random salt.
- Session tokens are 256-bit random values. Only their SHA-256 hash is stored, so a database leak does not
  yield usable sessions. Cookies are HttpOnly + SameSite=Strict (+ Secure when served over TLS).
- Sessions expire after an idle timeout and an absolute lifetime, and can be revoked (logout, admin action).
- Every state-changing request from a browser must carry the session's CSRF token.
- Permissions are checked server-side on every route; access is denied by default.
- Secrets are never written to the audit log.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from .db import connect, utc_iso

# ------------------------------------------------------------------ permissions
PERMISSIONS = {
    "ops.view": "View live operations: map, fleet, alerts, equipment pages",
    "analytics.view": "View production, equipment, fuel, maintenance and shift analytics",
    "finance.view": "View financial impact analysis and scenarios",
    "workorders.manage": "Acknowledge and complete maintenance work orders",
    "integration.view": "View ERP integration status, timeline and reconciliation",
    "integration.replay": "Replay dead-lettered integration events",
    "dq.view": "View the data quality centre and rejected records",
    "dq.resolve": "Update data quality issue status and notes",
    "export.view": "Download Power BI exports and shift reports",
    "copilot.use": "Use the read-only Mine Ops Copilot",
    "settings.edit": "Change targets, shifts and financial assumptions",
    "simulation.run": "Inject simulated faults and run demonstration scenarios",
    "users.manage": "Create users, change roles, revoke sessions",
    "audit.view": "View the audit log",
    "security.view": "View the security centre and controls register",
    "monitor.view": "View API monitoring and system health",
}
_ALL = set(PERMISSIONS)
ROLES = {
    "sysadmin": ("System Administrator", _ALL),
    "ops_manager": ("Operations Manager", {
        "ops.view", "analytics.view", "finance.view", "workorders.manage", "integration.view", "dq.view",
        "export.view", "copilot.use", "settings.edit", "simulation.run", "monitor.view"}),
    "shift_supervisor": ("Shift Supervisor", {
        "ops.view", "analytics.view", "workorders.manage", "dq.view", "export.view", "copilot.use"}),
    "maintenance_engineer": ("Maintenance Engineer", {
        "ops.view", "analytics.view", "workorders.manage", "integration.view", "dq.view", "copilot.use"}),
    "business_analyst": ("Business Analyst", {
        "ops.view", "analytics.view", "finance.view", "dq.view", "export.view", "copilot.use", "integration.view"}),
    "data_engineer": ("Data Engineer", {
        "ops.view", "analytics.view", "integration.view", "integration.replay", "dq.view", "dq.resolve",
        "export.view", "monitor.view", "copilot.use"}),
    "executive": ("Read-only Executive", {"ops.view", "analytics.view", "finance.view", "export.view"}),
}


def permission_matrix_markdown():
    roles = list(ROLES)
    head = "| Permission | " + " | ".join(ROLES[r][0] for r in roles) + " |"
    sep = "|---|" + "---|" * len(roles)
    rows = [f"| `{p}`: {d} | " + " | ".join("Yes" if p in ROLES[r][1] else "" for r in roles) + " |"
            for p, d in PERMISSIONS.items()]
    return "\n".join([head, sep, *rows])


# ------------------------------------------------------------------ schema
AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL,
    pw_hash       TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    csrf_token   TEXT NOT NULL,
    created_at   REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    expires_at   REAL NOT NULL,
    revoked_at   REAL,
    ip           TEXT,
    user_agent   TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    role      TEXT,
    action    TEXT NOT NULL,
    resource  TEXT,
    outcome   TEXT NOT NULL,
    detail    TEXT,
    ip        TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_ts ON audit_log(ts);
"""

SECRET_KEYS = re.compile(r"pass(word)?|token|secret|authorization|cookie|api[_-]?key|csrf", re.I)


def redact(obj, depth=0):
    """Remove anything that looks like a credential before it can reach a log."""
    if depth > 4:
        return "[truncated]"
    if isinstance(obj, dict):
        return {k: ("[redacted]" if SECRET_KEYS.search(str(k)) else redact(v, depth + 1)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, depth + 1) for v in obj[:20]]
    if isinstance(obj, str):
        return obj[:300]
    return obj


# ------------------------------------------------------------------ passwords
_N, _R, _P = 14, 8, 1


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** _N, r=_R, p=_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password, stored):
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=2 ** int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password("dummy-password-for-timing")


def password_problem(password, username=""):
    if not isinstance(password, str) or len(password) < 12:
        return "password must be at least 12 characters"
    if len(password) > 200:
        return "password too long"
    if username and len(username) >= 3 and username.lower() in password.lower():
        return "password must not contain the username"
    return None


# ------------------------------------------------------------------ principal
@dataclass
class Principal:
    user_id: int
    username: str
    display_name: str
    role: str
    perms: frozenset
    csrf: str = ""
    token_hash: str = ""
    kind: str = "user"          # user | device | anonymous-legacy
    extra: dict = field(default_factory=dict)

    def can(self, perm):
        return perm in self.perms


LEGACY_OPEN = Principal(0, "legacy-open-mode", "Open mode (tests only)", "sysadmin", frozenset(_ALL), kind="legacy")


class RateLimiter:
    """Failed-login throttling: 5 failures per user+IP (and 25 per IP) within 10 minutes locks for 5 minutes."""

    def __init__(self, clock=time.time, per_key=5, per_ip=25, window=600, lock=300):
        self.clock, self.per_key, self.per_ip, self.window, self.lock = clock, per_key, per_ip, window, lock
        self._fails, self._locked, self._mu = {}, {}, threading.Lock()

    def _prune(self, key, now):
        self._fails[key] = [t for t in self._fails.get(key, []) if now - t < self.window]

    def retry_after(self, ip, username):
        now = self.clock()
        with self._mu:
            return max(0, max(self._locked.get(("u", ip, username.lower()), 0), self._locked.get(("ip", ip), 0)) - now)

    def failure(self, ip, username):
        now = self.clock()
        with self._mu:
            for key, limit in ((("u", ip, username.lower()), self.per_key), (("ip", ip), self.per_ip)):
                self._prune(key, now)
                self._fails.setdefault(key, []).append(now)
                if len(self._fails[key]) >= limit:
                    self._locked[key] = now + self.lock
                    self._fails[key] = []

    def success(self, ip, username):
        with self._mu:
            self._fails.pop(("u", ip, username.lower()), None)


class TokenBucket:
    """Per-principal request limiter."""

    def __init__(self, rate_per_s=10.0, burst=120, clock=time.time):
        self.rate, self.burst, self.clock = rate_per_s, burst, clock
        self._b, self._mu = {}, threading.Lock()

    def allow(self, key):
        now = self.clock()
        with self._mu:
            tokens, last = self._b.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens < 1:
                self._b[key] = (tokens, now)
                return False, (1 - tokens) / self.rate
            self._b[key] = (tokens - 1, now)
            return True, 0.0


# ------------------------------------------------------------------ service
class Auth:
    def __init__(self, db_path, clock=time.time, idle_s=1800, absolute_s=8 * 3600, secure_cookies=False):
        self.path, self.clock = db_path, clock
        self.idle_s, self.absolute_s, self.secure_cookies = idle_s, absolute_s, secure_cookies
        self.limiter = RateLimiter(clock)
        self._mu = threading.Lock()
        with connect(db_path) as c:
            c.executescript(AUTH_SCHEMA)

    # -- audit ---------------------------------------------------------------
    def audit(self, actor, action, resource="", outcome="success", detail=None, role=None, ip=""):
        text = json.dumps(redact(detail)) if detail is not None and not isinstance(detail, str) else (detail or "")
        with self._mu, connect(self.path) as c:
            c.execute("INSERT INTO audit_log(ts, actor, role, action, resource, outcome, detail, ip) VALUES (?,?,?,?,?,?,?,?)",
                      (utc_iso(self.clock()), actor, role, action, resource, outcome, text[:500], ip))

    def audit_rows(self, limit=200, offset=0, action=None, actor=None):
        sql, args = "SELECT * FROM audit_log WHERE 1=1", []
        if action:
            sql += " AND action LIKE ?"; args.append(action + "%")
        if actor:
            sql += " AND actor=?"; args.append(actor)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        with connect(self.path) as c:
            return [dict(r) for r in c.execute(sql, (*args, min(limit, 500), offset))]

    # -- users -----------------------------------------------------------------
    def create_user(self, username, display_name, role, password, actor="system", ip=""):
        if role not in ROLES:
            raise ValueError("unknown role")
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", username or ""):
            raise ValueError("username must be 3-40 characters: letters, digits, . _ -")
        problem = password_problem(password, username)
        if problem:
            raise ValueError(problem)
        with self._mu, connect(self.path) as c:
            try:
                cur = c.execute("INSERT INTO users(username, display_name, role, pw_hash, created_at) VALUES (?,?,?,?,?)",
                                (username, (display_name or username)[:80], role, hash_password(password), utc_iso(self.clock())))
            except Exception as e:
                if "UNIQUE" in str(e):
                    raise ValueError("username already exists")
                raise
            uid = cur.lastrowid
        self.audit(actor, "user.create", f"user:{username}", detail={"role": role}, ip=ip)
        return uid

    def users(self):
        with connect(self.path) as c:
            rows = [dict(r) for r in c.execute(
                "SELECT u.id, u.username, u.display_name, u.role, u.active, u.created_at, u.last_login_at,"
                " (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.revoked_at IS NULL AND s.expires_at>?) AS live_sessions"
                " FROM users u ORDER BY u.id", (self.clock(),))]
        for r in rows:
            r["role_label"] = ROLES[r["role"]][0] if r["role"] in ROLES else r["role"]
        return rows

    def _active_admins(self, c, excluding=None):
        return c.execute("SELECT COUNT(*) FROM users WHERE role='sysadmin' AND active=1 AND id != ?", (excluding or -1,)).fetchone()[0]

    def set_role(self, user_id, role, actor, ip=""):
        if role not in ROLES:
            raise ValueError("unknown role")
        with self._mu, connect(self.path) as c:
            row = c.execute("SELECT username, role FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise LookupError("user not found")
            if row["role"] == "sysadmin" and role != "sysadmin" and self._active_admins(c, user_id) == 0:
                raise ValueError("cannot remove the last active system administrator")
            c.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
        self.audit(actor, "user.role_change", f"user:{row['username']}", detail={"from": row["role"], "to": role}, ip=ip)
        self.revoke_sessions(user_id, actor, ip, quiet=True)      # force re-login so new permissions apply cleanly

    def set_active(self, user_id, active, actor, ip=""):
        with self._mu, connect(self.path) as c:
            row = c.execute("SELECT username, role FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise LookupError("user not found")
            if not active and row["role"] == "sysadmin" and self._active_admins(c, user_id) == 0:
                raise ValueError("cannot disable the last active system administrator")
            c.execute("UPDATE users SET active=? WHERE id=?", (1 if active else 0, user_id))
        self.audit(actor, "user.enable" if active else "user.disable", f"user:{row['username']}", ip=ip)
        if not active:
            self.revoke_sessions(user_id, actor, ip, quiet=True)

    def reset_password(self, user_id, actor, ip=""):
        """Sets a random one-time password and returns it once. It is never stored or logged in clear text."""
        temp = secrets.token_urlsafe(14)
        with self._mu, connect(self.path) as c:
            row = c.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
            if not row:
                raise LookupError("user not found")
            c.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(temp), user_id))
        self.audit(actor, "user.password_reset", f"user:{row['username']}", ip=ip)
        self.revoke_sessions(user_id, actor, ip, quiet=True)
        return temp

    def change_password(self, principal, current, new, ip=""):
        with self._mu, connect(self.path) as c:
            row = c.execute("SELECT pw_hash FROM users WHERE id=?", (principal.user_id,)).fetchone()
        if not row or not verify_password(current or "", row["pw_hash"]):
            self.audit(principal.username, "user.password_change", f"user:{principal.username}", "failure", "wrong current password", principal.role, ip)
            raise ValueError("current password is incorrect")
        problem = password_problem(new, principal.username)
        if problem:
            raise ValueError(problem)
        with self._mu, connect(self.path) as c:
            c.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(new), principal.user_id))
        self.audit(principal.username, "user.password_change", f"user:{principal.username}", role=principal.role, ip=ip)

    # -- login / sessions ---------------------------------------------------------
    def login(self, username, password, ip="", user_agent=""):
        """Returns (token, principal) or raises PermissionError(message, retry_after)."""
        username = (username or "")[:60]
        wait = self.limiter.retry_after(ip, username)
        if wait > 0:
            self.audit(username or "?", "auth.login", "session", "blocked", "rate limited", ip=ip)
            raise PermissionError("too many failed attempts", int(wait) + 1)
        with connect(self.path) as c:
            row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        ok = verify_password(password or "", row["pw_hash"] if row else _DUMMY)
        if not row or not ok or not row["active"]:
            self.limiter.failure(ip, username)
            self.audit(username or "?", "auth.login", "session", "failure", "invalid credentials", ip=ip)
            raise PermissionError("invalid username or password", 0)
        self.limiter.success(ip, username)
        token, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), self.clock()
        with self._mu, connect(self.path) as c:
            c.execute("INSERT INTO sessions(token_hash, user_id, csrf_token, created_at, last_seen_at, expires_at, ip, user_agent)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      (self._h(token), row["id"], csrf, now, now, now + self.absolute_s, ip, (user_agent or "")[:200]))
            c.execute("UPDATE users SET last_login_at=? WHERE id=?", (utc_iso(now), row["id"]))
        self.audit(row["username"], "auth.login", "session", role=row["role"], ip=ip)
        return token, self._principal(row, csrf, self._h(token))

    @staticmethod
    def _h(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _principal(user_row, csrf, token_hash):
        label, perms = ROLES.get(user_row["role"], ("Unknown", set()))
        return Principal(user_row["id"], user_row["username"], user_row["display_name"], user_row["role"],
                         frozenset(perms), csrf, token_hash)

    def authenticate(self, token):
        """Resolve a session cookie value to a Principal, or None if missing/expired/revoked."""
        if not token or len(token) > 100:
            return None
        th, now = self._h(token), self.clock()
        with connect(self.path) as c:
            s = c.execute("SELECT * FROM sessions WHERE token_hash=?", (th,)).fetchone()
            if not s or s["revoked_at"] is not None or now > s["expires_at"] or now - s["last_seen_at"] > self.idle_s:
                return None
            u = c.execute("SELECT * FROM users WHERE id=?", (s["user_id"],)).fetchone()
            if not u or not u["active"]:
                return None
            if now - s["last_seen_at"] > 30:                       # throttle write amplification
                c.execute("UPDATE sessions SET last_seen_at=? WHERE token_hash=?", (now, th))
        return self._principal(u, s["csrf_token"], th)

    def logout(self, principal, ip=""):
        with self._mu, connect(self.path) as c:
            c.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?", (self.clock(), principal.token_hash))
        self.audit(principal.username, "auth.logout", "session", role=principal.role, ip=ip)

    def revoke_sessions(self, user_id, actor, ip="", quiet=False):
        with self._mu, connect(self.path) as c:
            n = c.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (self.clock(), user_id)).rowcount
            name = (c.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone() or {"username": "?"})["username"]
        if not quiet:
            self.audit(actor, "session.revoke", f"user:{name}", detail={"sessions": n}, ip=ip)
        return n

    def session_cookie(self, token, clear=False):
        flags = "HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if self.secure_cookies else "")
        if clear:
            return f"mo_session=; Max-Age=0; {flags}"
        return f"mo_session={token}; Max-Age={self.absolute_s}; {flags}"


def parse_cookie(header, name="mo_session"):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None


def seed_demo_users(auth, creds_path):
    """Create one account per role with random passwords, only when there are no users yet.
    Passwords are written once to a 0600 file that is excluded from source control."""
    if auth.users():
        return None
    names = {"sysadmin": "admin", "ops_manager": "ops.manager", "shift_supervisor": "supervisor",
             "maintenance_engineer": "maintenance", "business_analyst": "analyst", "data_engineer": "data.engineer",
             "executive": "executive"}
    lines = ["# Synthetic demo accounts for the local Perth Mine Ops demo. Generated on first run. Do not commit.", ""]
    for role, username in names.items():
        pw = secrets.token_urlsafe(12) + "aA1"
        auth.create_user(username, ROLES[role][0] + " (demo)", role, pw, actor="system")
        lines.append(f"{username:15} {pw:24} {ROLES[role][0]}")
    fd = os.open(creds_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    return names
