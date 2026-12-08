"""
Central configuration. Everything is read from environment variables
(populated from .env via python-dotenv in app.py), so switching
SQLite -> PostgreSQL, or pointing at a real InfluxDB/Grafana/Teams
webhook, never requires touching code.
"""
import os


class Config:
    # ── Database ──────────────────────────────────────────
    # SQLAlchemy connection string. SQLite by default; change to a
    # postgresql+psycopg2://... URL to move to PostgreSQL with zero
    # code changes (models.py works unchanged on both).
    # A relative sqlite path ("sqlite:///nta.db") used to resolve against whatever
    # folder/Flask version happened to run the app, so a different working directory
    # silently created a NEW EMPTY database (that is how users "disappeared").
    # It is now pinned to backend/instance/nta.db, regardless of where you start it.
    _BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
    _raw_url = os.getenv("DATABASE_URL", "sqlite:///nta.db")
    if _raw_url.startswith("sqlite:///") and not _raw_url.startswith("sqlite:////") \
            and not _raw_url[10:].startswith(("/", ":")) and not (len(_raw_url) > 11 and _raw_url[11] == ":"):
        _name = _raw_url[len("sqlite:///"):]
        if _name and _name != ":memory:":
            _raw_url = "sqlite:///" + os.path.join(_BACKEND_DIR, "instance", os.path.basename(_name)).replace("\\", "/")
    DATABASE_URL = _raw_url
    SQLALCHEMY_DATABASE_URI = DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # ── SNMP trap listener ────────────────────────────────
    SNMP_TRAP_HOST = os.getenv("SNMP_TRAP_HOST", "0.0.0.0")
    SNMP_TRAP_PORT = int(os.getenv("SNMP_TRAP_PORT", "1162"))
    SNMP_COMMUNITY = os.getenv("SNMP_COMMUNITY", "public")

    # ── gNMI telemetry ─────────────────────────────────────
    GNMI_POLL_INTERVAL_SECONDS = int(os.getenv("GNMI_POLL_INTERVAL_SECONDS", "15"))

    # ── InfluxDB ───────────────────────────────────────────
    INFLUXDB_URL = os.getenv("INFLUXDB_URL", "http://localhost:8086")
    INFLUXDB_TOKEN = os.getenv("INFLUXDB_TOKEN", "")
    INFLUXDB_ORG = os.getenv("INFLUXDB_ORG", "nta-org")
    INFLUXDB_BUCKET = os.getenv("INFLUXDB_BUCKET", "network_metrics")

    # ── Grafana ────────────────────────────────────────────
    GRAFANA_DASHBOARD_URL = os.getenv("GRAFANA_DASHBOARD_URL", "")

    # ── Email ──────────────────────────────────────────────
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    ALERT_EMAIL_FROM = os.getenv("ALERT_EMAIL_FROM", "")
    ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO", "")

    # ── Teams ──────────────────────────────────────────────
    TEAMS_WEBHOOK_URL = os.getenv("TEAMS_WEBHOOK_URL", "")

    # ── Flask ──────────────────────────────────────────────
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-secret")
    FLASK_PORT = int(os.getenv("FLASK_PORT", "5000"))

    # ── Threshold rules (LOS / Link Down) ─────────────────
    # Interface operational states that should raise a ticket.
    ALERTING_OPER_STATES = {"down", "lowerLayerDown", "los", "testing"}
