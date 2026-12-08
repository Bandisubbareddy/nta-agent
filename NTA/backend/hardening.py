"""
Production hardening: security headers, JSON error handling (no stack traces to
clients), health probes for load balancers / Docker, and guards for the two
endpoints that send commands to live network devices.
"""
import os
import re
import uuid
import logging
import threading

from flask import jsonify, request
from werkzeug.exceptions import HTTPException

log = logging.getLogger("nta.hardening")


def init_hardening(app):
    grafana = os.getenv("GRAFANA_DASHBOARD_URL", "").strip()
    frame_src = ""
    m = re.match(r"^(https?://[^/]+)", grafana)
    if m:
        frame_src = f" frame-src {m.group(1)};"
    csp = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
           "connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'self'; form-action 'self'; "
           "frame-ancestors 'self';" + frame_src)
    hsts = os.getenv("FORCE_HTTPS", "").lower() in ("1", "true", "yes")

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not request.path.startswith("/api/ownership/ack/"):          # that page has inline styles
            resp.headers.setdefault("Content-Security-Policy", csp)
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        if hsts:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    # ── errors: always JSON on the API, never a stack trace ─────────────────
    def _wants_json():
        return request.path.startswith("/api/")

    @app.errorhandler(HTTPException)
    def _http_error(e):
        if _wants_json():
            return jsonify({"error": e.description or e.name, "code": e.code}), e.code
        return e

    @app.errorhandler(Exception)
    def _unhandled(e):
        ref = uuid.uuid4().hex[:8]
        log.exception("Unhandled error [%s] on %s %s", ref, request.method, request.path)
        if _wants_json():
            return jsonify({"error": "Internal server error", "ref": ref}), 500
        return "Internal server error", 500

    # ── probes (no auth, no secrets) ─────────────────────────────────────────
    @app.get("/api/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.get("/api/readyz")
    def readyz():
        from db import db
        checks = {}
        try:
            db.session.execute(db.text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as e:
            log.warning("readyz: database check failed: %s", e)
            checks["database"] = "failed"
        if app.config.get("COLLECTORS_EXPECTED"):
            alive = {t.name for t in threading.enumerate() if t.is_alive()}
            for name in ("health-cycle", "routing-cycle"):
                checks[name] = "ok" if name in alive else "stopped"
        ok = all(v == "ok" for v in checks.values())
        return jsonify({"status": "ready" if ok else "degraded", "checks": checks}), (200 if ok else 503)


# ── command guards ───────────────────────────────────────────────────────────
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f;&`$<>]")
_READONLY = re.compile(r"^\s*(show|display|ping|traceroute|tracepath|info|terminal\s+length|monitor\s+traffic)\b", re.I)
_FILE_PIPE = re.compile(r"\|\s*(redirect|tee|append|save|exec)\b", re.I)


def validate_readonly_command(cmd) -> str | None:
    """None if `cmd` is safe to run from the dashboard's CLI box, else the reason."""
    if not isinstance(cmd, str) or not cmd.strip():
        return "command is required"
    if len(cmd) > 300:
        return "command is too long"
    if _BAD_CHARS.search(cmd) or "\n" in cmd or "\r" in cmd:
        return "command contains characters that are not allowed"
    if not _READONLY.match(cmd):
        return "only read-only commands are allowed here (show / display / ping / traceroute). Use Apply Fix for changes."
    if _FILE_PIPE.search(cmd):
        return "output redirection is not allowed"
    return None


_DESTRUCTIVE = re.compile(
    r"(^|\s)(reload|reboot|halt|erase|format|zeroize|factory[- ]reset|write\s+erase|boot\s+system|"
    r"delete\s+(/\S+\s+)?(flash|bootflash|disk\d?|nvram|harddisk|file)\S*|"
    r"request\s+system\s+(reboot|halt|power-off|zeroize)|crypto\s+key\s+zeroize|"
    r"no\s+router\s+(bgp|ospf|isis)|no\s+ip\s+routing|username|aaa\s+new-model)(\s|$)", re.I)


def validate_fix_commands(commands) -> str | None:
    """Guard for 'Apply Fix' (admin only): no control characters, bounded size,
    nothing that wipes, reboots or locks the device out."""
    if not isinstance(commands, list) or not commands:
        return "commands[] is required"
    if len(commands) > 50:
        return "too many commands (max 50)"
    for c in commands:
        if not isinstance(c, str) or not c.strip():
            return "every command must be a non-empty string"
        if len(c) > 300:
            return "a command is too long"
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f`]", c) or "\n" in c or "\r" in c:
            return "commands must be single lines without control characters"
        if _DESTRUCTIVE.search(c):
            return f"blocked: '{c.strip()[:60]}' can wipe, reboot or lock out the device — do this by hand on the device"
    return None
