"""Security controls register. Each entry says what the control is, where it is implemented, how it is tested, and whether it
is fully in place. This is a statement about this demo, not a certification: nothing here has been independently audited."""

CONTROLS = [
    # id, area, control, implementation, test, status
    ("AUTH-1", "Authentication", "Passwords hashed with scrypt (N=2^14, r=8, p=1) and a per-user random salt; constant-time comparison",
     "minops/security.py hash_password / verify_password", "test_security.PasswordTests", "implemented"),
    ("AUTH-2", "Authentication", "Minimum password length of 12; username cannot be reused inside the password",
     "security.password_problem", "test_security.PasswordTests", "implemented"),
    ("AUTH-3", "Authentication", "Session tokens are 256-bit random values; only a SHA-256 hash is stored, so a database leak does not yield live sessions",
     "security.Auth.login", "test_security.SessionTests", "implemented"),
    ("AUTH-4", "Authentication", "Session cookie is HttpOnly and SameSite=Strict (Secure when served over TLS)",
     "security.Auth.session_cookie", "test_security.SessionTests", "implemented"),
    ("AUTH-5", "Authentication", "Idle timeout 30 min, absolute lifetime 8 h, server-side revocation on logout, role change, deactivation and password change",
     "security.Auth.authenticate / revoke_sessions", "test_security.SessionTests", "implemented"),
    ("AUTH-6", "Authentication", "Login rate limiting: 5 failures per user and address, 25 per address, within 10 min locks for 5 min; unknown users take the same time as wrong passwords",
     "security.RateLimiter", "test_security.LoginTests", "implemented"),
    ("AUTH-7", "Authentication", "Multi-factor authentication for privileged accounts", "not implemented", "-", "gap: required before any hosted use"),
    ("AUTH-8", "Authentication", "Federated identity provider (OIDC)", "not implemented; local accounts only", "-", "gap: recommended for hosted use"),
    ("AUTHZ-1", "Authorisation", "Role-based access control with seven roles and sixteen permissions; every route declares its permission and undeclared routes do not exist",
     "web.Api.route, security.ROLES", "test_security.RbacTests", "implemented"),
    ("AUTHZ-2", "Authorisation", "The live event stream requires the same session and permission; a revoked session is disconnected at the next keepalive",
     "web.Handler._stream", "test_security.StreamTests", "implemented"),
    ("AUTHZ-3", "Authorisation", "Dashboard access is separate from simulation administration (simulation.run) and from user management (users.manage)",
     "security.ROLES", "test_security.RbacTests", "implemented"),
    ("AUTHZ-4", "Authorisation", "Object-level access: this demo has one site and no per-record ownership, so object checks reduce to role permissions",
     "n/a", "-", "partial: single-tenant by design"),
    ("DATA-1", "Data protection", "All SQL is parameterised; the only dynamic fragments are fixed column lists chosen in code",
     "all minops/*.py", "test_security.InjectionTests", "implemented"),
    ("DATA-2", "Data protection", "Input validation on every ingestion and API body: types, ranges, finite numbers, size limit 256 KiB",
     "ops.validate, web.MAX_BODY", "test_platform, test_security.HardeningTests", "implemented"),
    ("DATA-3", "Data protection", "Device ingestion uses a separate random device key, never a user session",
     "web.Handler._handle (kind=device)", "test_security.DeviceTests", "implemented"),
    ("DATA-4", "Data protection", "Secrets are generated per install into data/ with mode 0600, excluded from git, and never sent to the browser or logged",
     "app.load_secrets, .gitignore, security.redact", "test_security.SecretsTests", "implemented"),
    ("DATA-5", "Data protection", "Backups use the SQLite online backup API and are written with mode 0600", "tools/backup.py", "test_security.BackupTests", "implemented"),
    ("DATA-6", "Data protection", "Encryption at rest", "not implemented; rely on disk or volume encryption", "-", "gap: deployment responsibility"),
    ("WEB-1", "Web", "Content-Security-Policy restricting scripts to same origin (no inline script), frame-ancestors none",
     "web.CSP", "test_security.HeaderTests", "implemented"),
    ("WEB-2", "Web", "X-Content-Type-Options, X-Frame-Options, Referrer-Policy, Permissions-Policy, Cache-Control no-store on API responses",
     "web.SEC_HEADERS", "test_security.HeaderTests", "implemented"),
    ("WEB-3", "Web", "CORS: no cross-origin access is granted (no wildcard); preflight is refused", "web.Handler.do_OPTIONS", "test_security.HeaderTests", "implemented"),
    ("WEB-4", "Web", "CSRF: state-changing requests need a per-session token header and a same-origin Origin header",
     "web.Handler._handle", "test_security.CsrfTests", "implemented"),
    ("WEB-5", "Web", "Per-user and per-device token-bucket request rate limits", "web.Api.bucket", "test_security.HardeningTests", "implemented"),
    ("WEB-6", "Web", "Errors returned to clients are generic with a request id; details go to the server log only", "web.Handler._dispatch", "test_security.HardeningTests", "implemented"),
    ("WEB-7", "Web", "TLS", "optional --tls-cert / --tls-key; localhost demo runs over HTTP", "manual", "partial: configure for any hosted use"),
    ("AUDIT-1", "Audit", "Audit log of logins, denials, CSRF rejections, user administration, settings, work-order actions, replays and simulation controls; passwords, tokens and secrets are redacted",
     "security.Auth.audit, security.redact", "test_security.AuditTests", "implemented"),
    ("AUDIT-2", "Audit", "Tamper-evident audit storage", "not implemented; the table is append-only by convention", "-", "gap"),
    ("SIM-1", "Safety", "The platform only receives simulated data. Nothing connects to real equipment or any real ERP; there is no outbound call except to the local simulated ERP",
     "design", "test_scenarios.IsolationTests", "implemented"),
    ("SIM-2", "Safety", "Demonstration scenarios run on separate in-memory instances and cannot change production data", "minops/scenarios.py", "test_scenarios.IsolationTests", "implemented"),
    ("COP-1", "Copilot", "The copilot is read-only: it routes questions to a fixed set of permission-checked query functions. It generates no SQL and issues no equipment commands",
     "minops/copilot.py", "test_copilot", "implemented"),
]


def register():
    return [dict(zip(("id", "area", "control", "implementation", "test", "status"), c)) for c in CONTROLS]


THREATS = [
    ("Stolen or guessed credentials", "Strong hashing, rate limiting, lockout, audit; MFA is a known gap", "AUTH-1, AUTH-6, AUTH-7"),
    ("Session theft via script injection", "CSP without inline script, HttpOnly cookie, output escaping in the UI", "WEB-1, AUTH-4"),
    ("Cross-site request forgery", "SameSite=Strict, per-session token, Origin check", "WEB-4"),
    ("Privilege escalation through an unprotected endpoint", "Declarative route table, deny by default, denial auditing", "AUTHZ-1"),
    ("Forged telemetry", "Separate device key, validation and range checks, data-quality register", "DATA-2, DATA-3"),
    ("SQL injection", "Parameterised queries only", "DATA-1"),
    ("Denial of service by request flooding", "Body limit, token buckets, bounded SSE queues; no claim of DoS resilience beyond that", "WEB-5"),
    ("Secret leakage via source control or logs", ".gitignore, 0600 files, redaction, no secrets in front-end code", "DATA-4, AUDIT-1"),
    ("A demonstration affecting live data", "Scenarios run on isolated instances", "SIM-2"),
]
