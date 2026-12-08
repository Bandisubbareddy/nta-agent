"""
NTA / NetFault Monitor — Flask backend.

    SNMP Trap / Telemetry Alert
               |
               v
         Flask Backend
               |
    Check threshold (LOS, Link Down)
               |
               v
      Create Ticket in Database
               |
               v
  Dashboard + Grafana + Email/Teams Alert

This process wires together every collector (SNMP trap listener, SNMP/SSH
poller, health checker, syslog listener) so they all funnel through
services/correlation.py -> ticket creation -> notifier.py, and serves the
built React dashboard (frontend/build) as the UI for it.

Run with: python app.py
Then open: http://localhost:5000
"""
import os
import re
import sys
import json
import queue
import logging
import threading
import time

from flask import Flask, jsonify, send_from_directory, Response, request
from flask_cors import CORS
from dotenv import load_dotenv

load_dotenv()

# routes/ and services/ do `import store`, `from services import X` as if
# backend/ itself were on sys.path (not backend.routes / backend.services),
# so make sure it is regardless of the working directory this is run from.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

FRONTEND_BUILD_DIR = os.path.join(os.path.dirname(BASE_DIR), "frontend", "build")

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format=_LOG_FORMAT)
if os.getenv("LOG_DIR"):
    # Optional rotating log file (10 MB x 5) next to the console output.
    try:
        from logging.handlers import RotatingFileHandler
        os.makedirs(os.environ["LOG_DIR"], exist_ok=True)
        _fh = RotatingFileHandler(os.path.join(os.environ["LOG_DIR"], "nta.log"),
                                  maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        _fh.setFormatter(logging.Formatter(_LOG_FORMAT))
        logging.getLogger().addHandler(_fh)
    except OSError as _e:
        logging.getLogger("nta.app").warning("LOG_DIR %s not usable: %s", os.environ["LOG_DIR"], _e)
log = logging.getLogger("nta.app")

import store
import auth
import hardening
from config import Config
from services.secret_key import get_secret_key


# ── Server-Sent Events hub ──────────────────────────────────────────────────
# poller.py / trap_listener.py / health.py / syslog_listener.py all call this
# same broadcast() with (event_type, data) whenever something changes, so the
# React dashboard updates the instant a collector sees it, not on a 5s poll.
_sse_clients: "list[dict]" = []        # {"q": Queue, "scope": None | frozenset of team domains}
_sse_lock = threading.Lock()
SSE_MAX_CLIENTS = int(os.getenv("SSE_MAX_CLIENTS", "100"))
SSE_MAX_AGE = int(os.getenv("SSE_MAX_AGE_SECONDS", "600"))   # then the browser reconnects with a fresh
                                                             # ticket: a disabled user or a changed team takes effect
_SSE_QUEUE_SIZE = 500          # a stalled browser must not grow memory without limit


def broadcast(event_type: str, data):
    from services import access
    payload = json.dumps({"type": event_type, "data": data}, default=str)
    with _sse_lock:
        clients = list(_sse_clients)
    for c in clients:
        # A team member only receives live events about their own team's tickets / alarms.
        try:
            if not access.event_visible(c["scope"], event_type, data):
                continue
        except Exception as e:                       # never leak because classification failed
            log.warning("live-event scope check failed (%s): event withheld", e)
            continue
        try:
            c["q"].put_nowait(payload)
        except queue.Full:
            # Client stopped reading: drop it; the browser reconnects and reloads state.
            with _sse_lock:
                if c in _sse_clients:
                    _sse_clients.remove(c)


def create_app():
    # Flask auto-registers its own "/static/<path:filename>" route from
    # static_folder, which otherwise wins over the catch-all route below
    # and 404s (it defaults to backend/static/, not the React build's
    # static assets). Point it straight at frontend/build/static/ instead,
    # since that's exactly the URL path the React build's index.html uses
    # (/static/js/main.*.js, /static/css/main.*.css).
    app = Flask(
        __name__,
        static_folder=os.path.join(FRONTEND_BUILD_DIR, "static"),
        static_url_path="/static",
    )
    # Accept "/api/alerts" AND "/api/alerts/" (older cached dashboards call the slashed
    # form and used to get a 404, which left the device list empty).
    app.url_map.strict_slashes = False
    # SECRET_KEY / FLASK_SECRET_KEY from .env, else a random key kept in DATA_DIR/secret_key
    # (never the guessable "dev-secret": it signs login tokens and keys the password vault).
    app.config["SECRET_KEY"] = get_secret_key()
    app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_REQUEST_BYTES", str(2 * 1024 * 1024)))
    if os.getenv("TRUST_PROXY", "").lower() in ("1", "true", "yes"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    # SQLite by default, PostgreSQL in prod -- see config.py / DATABASE_URL.
    # This is the "Create Ticket in Database" persistence layer: store.py
    # writes through to it on every create/update (see store.init_db below).
    app.config["SQLALCHEMY_DATABASE_URI"] = Config.SQLALCHEMY_DATABASE_URI
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = Config.SQLALCHEMY_TRACK_MODIFICATIONS
    # routes/diagnostics.py and routes/compliance.py read current_app.config["broadcast"]
    # on every request (Diagnose, Apply Fix, baseline capture) — without this line that's
    # a KeyError -> 500 the instant any of those are hit.
    app.config["broadcast"] = broadcast
    # The dashboard is served by this same server, so CORS is off unless you list origins
    # (CORS_ORIGINS=http://localhost:3000 for the React dev server).
    _origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
    if _origins:
        CORS(app, resources={r"/api/*": {"origins": _origins}})

    # ── Register every v2 (store.py-backed) blueprint ──────────────────────
    from routes.devices import bp as devices_bp
    from routes.alerts import bp as alerts_bp
    from routes.tickets import bp as tickets_bp
    from routes.health import bp as health_bp
    from routes.diagnostics import bp as diagnostics_bp
    from routes.incidents import bp as incidents_bp
    from routes.notifications import bp as notifications_bp
    from routes.rules import bp as rules_bp
    from routes.topology import bp as topology_bp
    from routes.compliance import bp as compliance_bp
    from routes.users import bp as users_bp
    from routes.settings import bp as settings_bp
    from routes.optical import bp as optical_bp
    from routes.ownership import bp as ownership_bp
    from routes.protocols import bp as protocols_bp
    from routes.alert_policy import bp as alert_policy_bp
    from routes.ospf import bp as ospf_bp

    for bp in (auth.bp, devices_bp, alerts_bp, tickets_bp, health_bp, diagnostics_bp,
               incidents_bp, notifications_bp, rules_bp, topology_bp, compliance_bp,
               users_bp, settings_bp, optical_bp, ownership_bp, protocols_bp, alert_policy_bp,
               ospf_bp):
        app.register_blueprint(bp)

    # Login / roles / audit, then security headers, JSON errors and health probes.
    app.before_request(auth.enforce)
    app.after_request(auth.audit)
    hardening.init_hardening(app)

    # Keep a plain-JSON copy of the users after every change (see services/user_guard.py).
    @app.after_request
    def _users_changed(resp):
        try:
            if request.path.startswith("/api/users") and request.method in ("POST", "PUT", "PATCH", "DELETE") \
                    and resp.status_code < 400:
                from services import user_guard
                user_guard.export_users(app)
        except Exception as e:
            log.warning("users backup after change failed: %s", e)
        return resp

    @app.get("/api/config")
    def frontend_config():
        return jsonify({"grafana_dashboard_url": os.getenv("GRAFANA_DASHBOARD_URL", "")})

    # ── SSE stream the React dashboard subscribes to (useSSE.js) ───────────
    @app.get("/api/events")
    def sse_stream():
        from services import access
        client_q: "queue.Queue" = queue.Queue(maxsize=_SSE_QUEUE_SIZE)
        client = {"q": client_q, "scope": access.current_scope()}      # fixed for the life of this stream
        with _sse_lock:
            if len(_sse_clients) >= SSE_MAX_CLIENTS:
                return jsonify({"error": "Too many live dashboards open — close one and retry."}), 503
            _sse_clients.append(client)

        def generate():
            try:
                started = time.time()
                yield f"data: {json.dumps({'type': 'connected'})}\n\n"
                while time.time() - started < SSE_MAX_AGE:
                    try:
                        payload = client_q.get(timeout=15)
                        yield f"data: {payload}\n\n"
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                with _sse_lock:
                    if client in _sse_clients:
                        _sse_clients.remove(client)

        return Response(generate(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ── Serve the built React dashboard ─────────────────────────────────────
    @app.get("/")
    @app.get("/<path:path>")
    def serve_react(path=""):
        # An unknown /api/... URL used to fall through to index.html, so the
        # dashboard got a web page where it expected JSON ("Unexpected token '<'").
        # Answer API paths with a proper JSON 404 instead.
        if path.startswith("api/"):
            return jsonify({"error": f"API endpoint /{path} not found — the backend may be running an older version; restart it."}), 404
        if path and os.path.exists(os.path.join(FRONTEND_BUILD_DIR, path)):
            return send_from_directory(FRONTEND_BUILD_DIR, path)
        # index.html must never be cached, or the browser keeps loading an old main.<hash>.js
        resp = send_from_directory(FRONTEND_BUILD_DIR, "index.html")
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    # Say exactly which UI bundle this server will hand out (helps spot "old build" mix-ups).
    try:
        _idx = open(os.path.join(FRONTEND_BUILD_DIR, "index.html"), encoding="utf-8").read()
        _m = re.search(r"main\.[0-9a-f]+\.js", _idx)
        print(f"[UI] Serving {FRONTEND_BUILD_DIR}  ->  {_m.group(0) if _m else 'index.html has no main bundle'}")
    except OSError as _e:
        print(f"[UI] WARNING: no frontend build at {FRONTEND_BUILD_DIR} ({_e}) - run: cd frontend && npm install && npm run build")

    return app


def _start_collectors():
    """Starts every collector on the SAME broadcast() function so a single
    SSE stream carries every kind of update, and every one of them raises
    alerts through services/correlation.raise_alert() -> ticket -> notify."""
    from services.trap_listener import start_trap_listener
    from services.poller import start_poller
    from services import health as health_service
    from services import correlation, alert_policy, backup

    # Close tickets/alarms of suppressed types left over from earlier runs, BEFORE any
    # collector starts. Users, devices and settings are not touched.
    try:
        correlation.purge_suppressed()
    except Exception as e:
        log.warning("Alert-policy cleanup skipped: %s", e)
    log.info("Alert policy %s — suppressed types: %s", "ON" if alert_policy.enabled() else "OFF",
             ", ".join(alert_policy.global_patterns()) or "(none)")
    app.config["COLLECTORS_EXPECTED"] = True      # /api/readyz now also checks the loops are alive

    start_trap_listener(broadcast)
    start_poller(broadcast)
    health_service.set_broadcast(broadcast)
    store.set_ticket_hook(broadcast)      # tickets created/updated anywhere -> live to the dashboard

    try:
        from services.syslog_listener import start_syslog_listener
        start_syslog_listener(broadcast)
    except Exception as e:
        log.warning("Syslog listener not started: %s", e)

    # services/health.py's run_health_cycle() isn't scheduled by poller.py,
    # so give it its own interval loop here (CPU/mem/bandwidth/errors/BGP/
    # OSPF/latency checks -> same threshold -> ticket -> notify pipeline).
    interval = health_service.HEALTH_INTERVAL

    def _health_loop():
        import time
        while True:
            try:
                health_service.run_health_cycle()
            except Exception as e:
                log.warning("Health cycle failed: %s", e)
            time.sleep(interval)

    threading.Thread(target=_health_loop, daemon=True, name="health-cycle").start()

    routing_interval = health_service.ROUTING_INTERVAL

    def _routing_loop():
        import time
        while True:
            try:
                health_service.run_routing_cycle()
            except Exception as e:
                log.warning("Routing cycle failed: %s", e)
            time.sleep(routing_interval)

    threading.Thread(target=_routing_loop, daemon=True, name="routing-cycle").start()
    try:
        backup.start_scheduler(app)
    except Exception as e:
        log.warning("Backup scheduler not started: %s", e)
    log.info("Collectors started: SNMP trap listener, poller, health cycle (%ss), syslog", interval)


app = create_app()

# Wires Flask-SQLAlchemy to `app`, creates tables if missing, and restores
# devices/alerts/tickets already in the database into store.py's in-memory
# dicts. Must run before load_devices_from_yaml(), which then merges
# devices.yaml's config on top (it already preserves any existing status/
# last_seen/created_at it finds per device id).
store.init_db(app)

log.info("Database: %s", Config.SQLALCHEMY_DATABASE_URI)
from services import user_guard
user_guard.restore_if_empty(app)      # never start with an empty Users list if a copy exists
user_guard.export_users(app)

auth.init_auth(app)        # creates auth tables + the first admin (needs the DB wired above)

with app.app_context():
    store.load_devices_from_yaml()

if __name__ == "__main__":
    _start_collectors()
    port = int(os.getenv("FLASK_PORT", "5000"))
    log.info("NetFault Monitor backend starting on port %s", port)
    log.warning("Running the Flask development server. For production use: gunicorn -c gunicorn.conf.py wsgi:app")
    app.run(host=os.getenv("FLASK_HOST", "0.0.0.0"), port=port, debug=False, use_reloader=False, threaded=True)
