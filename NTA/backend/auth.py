"""
Authentication, roles and audit log.

  * Every /api/* request needs a signed token (Authorization: Bearer ...) except
    the public paths below (login, health probes, the emailed one-click ack link).
  * Roles:  viewer  = read only
            operator = + acknowledge / resolve / diagnose / poll / read-only CLI
            admin    = + devices & credentials, users, settings, rules, "Apply Fix"
  * Passwords are stored as salted scrypt hashes; login attempts are rate limited;
    every write is recorded in the audit log (no request bodies, no secrets).
  * AUTH_ENABLED=false switches all of this off (development / tests only).
"""
import os
import re
import time
import hashlib
import logging
import secrets
import threading
from datetime import datetime

from flask import Blueprint, request, jsonify, g
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.security import generate_password_hash, check_password_hash

from db import db
import models

log = logging.getLogger("nta.auth")
bp = Blueprint("auth", __name__)

ROLE_RANK = {"viewer": 1, "operator": 2, "admin": 3}
ROLES = list(ROLE_RANK)
TOKEN_TTL = int(os.getenv("AUTH_TOKEN_TTL_HOURS", "12")) * 3600
SSE_TICKET_TTL = 60
MIN_PASSWORD = 10
MAX_FAILS = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
LOCK_SECONDS = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15")) * 60
AUDIT_KEEP = int(os.getenv("AUDIT_KEEP_ROWS", "20000"))

# Reachable without a token. The ack link carries its own per-ticket token.
PUBLIC_PATHS = {"/api/auth/login", "/api/healthz", "/api/readyz"}
PUBLIC_PREFIXES = ("/api/ownership/ack/",)


def enabled() -> bool:
    return os.getenv("AUTH_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


_ser = None
_DUMMY_HASH = generate_password_hash("not-a-real-password-just-for-timing")


def init_auth(app):
    global _ser
    _ser = URLSafeTimedSerializer(app.config["SECRET_KEY"])
    if not enabled():
        log.warning("AUTH_ENABLED=false — the API is OPEN to anyone who can reach it. Never run like this in production.")
        return
    with app.app_context():
        db.create_all()
        _bootstrap_admin(app)


def _bootstrap_admin(app):
    if models.AuthUser.query.count():
        return
    name = (os.getenv("ADMIN_USERNAME") or "admin").strip().lower()
    pw = os.getenv("ADMIN_PASSWORD") or ""
    generated = False
    if len(pw) < MIN_PASSWORD:
        if pw:
            log.warning("ADMIN_PASSWORD is shorter than %d characters — generating a random one instead.", MIN_PASSWORD)
        pw, generated = secrets.token_urlsafe(14), True
    db.session.add(models.AuthUser(username=name, password_hash=generate_password_hash(pw), role="admin",
                                   created_at=datetime.utcnow().isoformat()))
    db.session.commit()
    if generated:
        log.warning("=" * 70)
        log.warning("FIRST START — admin account created.  username: %s   password: %s", name, pw)
        log.warning("Log in and change it now (Admin tab). This is shown only once.")
        log.warning("=" * 70)
    else:
        log.info("Admin account '%s' created from ADMIN_USERNAME / ADMIN_PASSWORD.", name)


# ── tokens ───────────────────────────────────────────────────────────────────
def _pv(user) -> str:
    """Changes whenever the password changes, so old tokens die with the old password."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:12]


def make_token(user) -> str:
    return _ser.dumps({"u": user.username, "v": _pv(user)}, salt="nta-auth")


def make_sse_ticket(user) -> str:
    return _ser.dumps({"u": user.username, "v": _pv(user)}, salt="nta-sse")


def _user_from(token: str, salt: str, max_age: int):
    try:
        data = _ser.loads(token, salt=salt, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    user = models.AuthUser.query.filter_by(username=data.get("u")).first()
    if not user or user.disabled or _pv(user) != data.get("v"):
        return None
    return user


# ── login throttling ─────────────────────────────────────────────────────────
_fails: dict = {}
_fails_lock = threading.Lock()


def _client_ip() -> str:
    return request.remote_addr or "?"


def _throttle_keys(username: str):
    return (f"ip:{_client_ip()}", f"user:{username}")


def _locked_for(username: str) -> int:
    now = time.time()
    with _fails_lock:
        left = 0
        for k in _throttle_keys(username):
            rec = _fails.get(k)
            if rec and rec["until"] > now:
                left = max(left, int(rec["until"] - now))
        return left


def _register_failure(username: str):
    now = time.time()
    with _fails_lock:
        for k in _throttle_keys(username):
            rec = _fails.setdefault(k, {"n": 0, "first": now, "until": 0})
            if now - rec["first"] > LOCK_SECONDS:
                rec.update(n=0, first=now, until=0)
            rec["n"] += 1
            if rec["n"] >= MAX_FAILS:
                rec["until"] = now + LOCK_SECONDS
        if len(_fails) > 5000:                                  # never grow without bound
            for k in [k for k, v in _fails.items() if v["until"] < now and now - v["first"] > LOCK_SECONDS]:
                _fails.pop(k, None)


def _clear_failures(username: str):
    with _fails_lock:
        for k in _throttle_keys(username):
            _fails.pop(k, None)


# ── what role does a request need? ───────────────────────────────────────────
_DEVICE_ITEM = re.compile(r"^/api/devices(/[^/]+)?$")


def required_role(method: str, path: str) -> str:
    path = path.rstrip("/") or "/"
    m = method.upper()
    if path in ("/api/auth/me", "/api/auth/change-password", "/api/auth/sse-ticket"):
        return "viewer"
    if path.startswith("/api/auth/users") or path == "/api/audit":
        return "admin"
    # Owner / manager views span every team, and these actions affect everyone -> admin only.
    if (path == "/api/ownership/owners" or path.startswith("/api/ownership/review")
            or path in ("/api/tickets/dedupe", "/api/tickets/assign-unassigned", "/api/optical/simulate")
            or (m == "POST" and path == "/api/alerts")             # manual / test alert injection
            or (m == "POST" and path.startswith("/api/notifications"))):
        return "admin"
    if m in ("GET", "HEAD", "OPTIONS"):
        if path.startswith(("/api/users", "/api/settings")):
            return "operator"                                    # contact phones / e-mail, mail & SMS config
        return "viewer"
    # ---- writes ----
    if (_DEVICE_ITEM.match(path)                                 # add / edit / delete a device (holds SSH credentials)
            or path.startswith(("/api/users", "/api/settings", "/api/rules", "/api/ownership"))
            or path == "/api/diagnostics/apply-fix"              # pushes configuration to a live router
            or path == "/api/ownership/test"):
        if path.startswith("/api/ownership/") and (path.endswith("/ack") or "/send" in path or "/email" in path
                                                    or path.endswith("/preview")):
            return "operator"                                    # day-to-day ticket handling
        return "admin"
    return "operator"


_stale_warned: dict = {}


def _warn_stale_client(path: str):
    """A request with NO credentials at all is almost always a browser tab still running an
    old dashboard build (cached JS from before login existed). Say so once per client per
    10 minutes instead of silently flooding the log with 401s."""
    key, now = _client_ip(), time.time()
    if now - _stale_warned.get(key, 0) < 600:
        return
    if len(_stale_warned) > 500:
        _stale_warned.clear()
    _stale_warned[key] = now
    log.warning("Unauthenticated request from %s (%s). If this repeats every few seconds a browser tab is "
                "running an OLD dashboard: close it, open the site again and hard-refresh (Ctrl+Shift+R), "
                "then sign in.", key, path)


def enforce():
    """before_request hook."""
    path = request.path
    if request.method == "OPTIONS" or not path.startswith("/api/"):
        return None
    if not enabled():
        g.user = {"username": "anonymous", "role": "admin"}
        return None
    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
        return None

    user = None
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        user = _user_from(header[7:].strip(), "nta-auth", TOKEN_TTL)
    elif path == "/api/events" and request.args.get("ticket"):        # EventSource cannot send headers
        user = _user_from(request.args["ticket"], "nta-sse", SSE_TICKET_TTL)
    if not user:
        if not header:
            _warn_stale_client(path)
        resp = jsonify({"error": "Authentication required", "code": "auth_required"})
        resp.status_code = 401
        resp.headers["WWW-Authenticate"] = "Bearer"
        return resp

    g.user = {"username": user.username, "role": user.role}
    need = required_role(request.method, path)
    if ROLE_RANK[user.role] < ROLE_RANK[need]:
        return jsonify({"error": f"Your role ({user.role}) cannot do this — {need} access is required.",
                        "code": "forbidden"}), 403
    return None


# ── audit log ────────────────────────────────────────────────────────────────
def audit(resp):
    """after_request hook: record every write and every login attempt."""
    try:
        path = request.path
        if not path.startswith("/api/") or path in ("/api/healthz", "/api/readyz"):
            return resp
        if request.method in ("GET", "HEAD", "OPTIONS") and path != "/api/auth/login":
            return resp
        if path == "/api/auth/sse-ticket":
            return resp
        who = getattr(g, "user", None) or {}
        detail = getattr(g, "audit_detail", None)
        row = models.AuditLog(ts=datetime.utcnow().isoformat(), username=who.get("username") or detail_user(),
                              role=who.get("role"), ip=_client_ip(), method=request.method, path=path[:250],
                              status=resp.status_code, detail=(detail or "")[:250])
        db.session.add(row)
        db.session.commit()
        if row.id % 200 == 0:
            cutoff = row.id - AUDIT_KEEP
            if cutoff > 0:
                models.AuditLog.query.filter(models.AuditLog.id < cutoff).delete()
                db.session.commit()
    except Exception as e:                                      # auditing must never break a request
        db.session.rollback()
        log.warning("audit log write failed: %s", e)
    return resp


def detail_user():
    return getattr(g, "attempted_user", None)


# ── routes ───────────────────────────────────────────────────────────────────
_COMMON = {"password", "passw0rd", "password1", "password123", "1234567890", "12345678910", "qwertyuiop",
           "qwerty12345", "letmein123", "welcome123", "admin12345", "changeme123", "iloveyou123"}


def _valid_password(pw: str, username: str):
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        return f"Password must be at least {MIN_PASSWORD} characters"
    if len(pw) > 200:
        return "Password is too long"
    low = pw.lower()
    if low == username.lower() or low == username.lower().split("@")[0]:
        return "Password must not be the same as the username"
    if low in _COMMON or len(set(pw)) < 4:
        return "That password is too easy to guess — choose something less predictable"
    return None


@bp.post("/api/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip().lower()[:64]
    password = str(data.get("password") or "")
    g.attempted_user = username
    if not enabled():
        return jsonify({"error": "Authentication is disabled on this server"}), 400
    left = _locked_for(username)
    if left:
        g.audit_detail = "locked out"
        return jsonify({"error": f"Too many failed attempts. Try again in {left // 60 + 1} minute(s).",
                        "code": "locked"}), 429
    user = models.AuthUser.query.filter_by(username=username).first()
    ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, password)   # same work either way
    if not (user and ok) or user.disabled:
        _register_failure(username)
        g.audit_detail = "bad credentials" if not (user and ok) else "account disabled"
        return jsonify({"error": "Wrong username or password"}), 401
    _clear_failures(username)
    user.last_login = datetime.utcnow().isoformat()
    db.session.commit()
    g.user = {"username": user.username, "role": user.role}
    return jsonify({"token": make_token(user), "expires_in": TOKEN_TTL, "user": _user_payload(user.username, user.role)})


def _user_payload(username: str, role: str) -> dict:
    """Who you are + which team's issues you can see (team: null = all teams, [] = none)."""
    from services import access
    scope = access.scope_for(username, role)
    return {"username": username, "role": role, "team": None if scope is None else sorted(scope)}


@bp.get("/api/auth/me")
def me():
    return jsonify(_user_payload(g.user["username"], g.user["role"]))


@bp.post("/api/auth/sse-ticket")
def sse_ticket():
    user = models.AuthUser.query.filter_by(username=g.user["username"]).first()
    if not user:                                                # AUTH_ENABLED=false
        return jsonify({"ticket": ""})
    return jsonify({"ticket": make_sse_ticket(user)})


@bp.post("/api/auth/change-password")
def change_password():
    data = request.get_json(silent=True) or {}
    user = models.AuthUser.query.filter_by(username=g.user["username"]).first()
    if not user:
        return jsonify({"error": "Not available when authentication is disabled"}), 400
    # Someone holding a stolen token must not be able to guess the current password at leisure:
    # wrong attempts count towards the same lock-out as the login form.
    left = _locked_for(user.username)
    if left:
        g.audit_detail = "password change locked out"
        return jsonify({"error": f"Too many wrong attempts. Try again in {left // 60 + 1} minute(s).",
                        "code": "locked"}), 429
    current, new = str(data.get("current") or ""), data.get("new")
    if not check_password_hash(user.password_hash, current):
        _register_failure(user.username)
        g.audit_detail = "password change: wrong current password"
        return jsonify({"error": "Current password is wrong"}), 400
    err = _valid_password(new, user.username)
    if not err and new == current:
        err = "The new password must be different from the current one"
    if err:
        return jsonify({"error": err}), 400
    _clear_failures(user.username)
    user.password_hash = generate_password_hash(new)
    db.session.commit()
    g.audit_detail = "password changed"
    return jsonify({"success": True, "token": make_token(user)})      # other sessions are signed out


def _active_admins(exclude_id=None):
    q = models.AuthUser.query.filter_by(role="admin", disabled=False)
    if exclude_id is not None:
        q = q.filter(models.AuthUser.id != exclude_id)
    return q.count()


@bp.get("/api/auth/users")
def list_auth_users():
    return jsonify([u.to_dict() for u in models.AuthUser.query.order_by(models.AuthUser.username).all()])


@bp.post("/api/auth/users")
def create_auth_user():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip().lower()
    role = str(data.get("role") or "viewer")
    if not re.fullmatch(r"[a-z0-9._@-]{3,64}", username):
        return jsonify({"error": "Username: 3-64 characters (letters, digits . _ @ -)"}), 400
    if role not in ROLE_RANK:
        return jsonify({"error": f"Role must be one of: {', '.join(ROLES)}"}), 400
    err = _valid_password(data.get("password"), username)
    if err:
        return jsonify({"error": err}), 400
    if models.AuthUser.query.filter_by(username=username).first():
        return jsonify({"error": f"'{username}' already exists"}), 409
    u = models.AuthUser(username=username, password_hash=generate_password_hash(data["password"]), role=role,
                        created_at=datetime.utcnow().isoformat())
    db.session.add(u)
    db.session.commit()
    g.audit_detail = f"created {username} ({role})"
    return jsonify(u.to_dict()), 201


@bp.patch("/api/auth/users/<int:uid>")
def update_auth_user(uid):
    u = db.session.get(models.AuthUser, uid)
    if not u:
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(silent=True) or {}
    changes = []
    if "role" in data:
        if data["role"] not in ROLE_RANK:
            return jsonify({"error": f"Role must be one of: {', '.join(ROLES)}"}), 400
        if u.role == "admin" and data["role"] != "admin" and _active_admins(exclude_id=u.id) == 0:
            return jsonify({"error": "Cannot demote the last active admin"}), 400
        u.role = data["role"]
        changes.append(f"role={u.role}")
    if "disabled" in data:
        if bool(data["disabled"]) and u.role == "admin" and _active_admins(exclude_id=u.id) == 0:
            return jsonify({"error": "Cannot disable the last active admin"}), 400
        u.disabled = bool(data["disabled"])
        changes.append(f"disabled={u.disabled}")
    if data.get("password"):
        err = _valid_password(data["password"], u.username)
        if err:
            return jsonify({"error": err}), 400
        u.password_hash = generate_password_hash(data["password"])
        changes.append("password reset")
    db.session.commit()
    g.audit_detail = f"{u.username}: " + ", ".join(changes)
    return jsonify(u.to_dict())


@bp.delete("/api/auth/users/<int:uid>")
def delete_auth_user(uid):
    u = db.session.get(models.AuthUser, uid)
    if not u:
        return jsonify({"error": "User not found"}), 404
    if u.username == g.user["username"]:
        return jsonify({"error": "You cannot delete your own account"}), 400
    if u.role == "admin" and not u.disabled and _active_admins(exclude_id=u.id) == 0:
        return jsonify({"error": "Cannot delete the last active admin"}), 400
    g.audit_detail = f"deleted {u.username}"
    db.session.delete(u)
    db.session.commit()
    return jsonify({"success": True})


@bp.get("/api/audit")
def get_audit():
    try:
        limit = max(1, min(int(request.args.get("limit", 200)), 1000))
    except ValueError:
        limit = 200
    rows = models.AuditLog.query.order_by(models.AuditLog.id.desc()).limit(limit).all()
    return jsonify([r.to_dict() for r in rows])
