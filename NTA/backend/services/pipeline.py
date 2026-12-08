"""
services/pipeline.py

Single, linear implementation of the workflow diagram:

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

This module is intentionally a thin orchestrator. It does NOT reimplement
SNMP parsing, threshold logic, ticket storage, or email/Teams sending —
those already exist in this codebase (trap_listener.py, rules.py, store.py,
notifier.py). It just calls them in the diagram's order, and adds the one
missing piece: writing accepted metrics to InfluxDB so Grafana has data.

Call handle_metric() from anywhere a value comes in (poller, gNMI, trap
handler) instead of calling store/notifier directly, so every source goes
through the same threshold -> ticket -> dashboard -> alert pipeline.
"""
import os
import time as _time
import logging

import store
from services import rules, correlation, notifier

logger = logging.getLogger("pipeline")

# ── InfluxDB (Grafana data source) ──────────────────────────────────────
# Accepts both INFLUX_* and INFLUXDB_* spellings — the rest of this codebase
# (config.py, services/influx_writer.py) uses INFLUXDB_*, so .env files
# written against those get honored here too instead of silently falling
# back to the netops/network_metrics defaults.
INFLUX_URL    = os.getenv("INFLUX_URL",    os.getenv("INFLUXDB_URL",    "http://localhost:8086"))
INFLUX_TOKEN  = os.getenv("INFLUX_TOKEN",  os.getenv("INFLUXDB_TOKEN",  ""))
INFLUX_ORG    = os.getenv("INFLUX_ORG",    os.getenv("INFLUXDB_ORG",    "netops"))
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", os.getenv("INFLUXDB_BUCKET", "network_metrics"))

_influx_client = None
_influx_write_api = None
_influx_down_until = 0.0        # after a failed write, skip Influx until this time (monotonic)
INFLUX_COOLDOWN_S = int(os.getenv("INFLUX_COOLDOWN_SECONDS", "60"))
INFLUX_TIMEOUT_MS = int(os.getenv("INFLUX_TIMEOUT_MS", "2000"))


def _get_influx():
    """Lazy-init so the app still runs if influxdb-client isn't installed
    or InfluxDB isn't reachable — metrics just won't be graphed."""
    global _influx_client, _influx_write_api
    if _influx_write_api is not None:
        return _influx_write_api
    try:
        from influxdb_client import InfluxDBClient
        from influxdb_client.client.write_api import SYNCHRONOUS
        _influx_client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG,
                                       timeout=INFLUX_TIMEOUT_MS)
        _influx_write_api = _influx_client.write_api(write_options=SYNCHRONOUS)
        logger.info(f"[pipeline] InfluxDB connected at {INFLUX_URL}")
    except Exception as e:
        logger.warning(f"[pipeline] InfluxDB unavailable ({e}) — Grafana graphing disabled.")
        _influx_write_api = False  # sentinel: "tried, failed, don't retry every call"
    return _influx_write_api or None


def write_metric(device: dict, metric: str, value: float, tags: dict | None = None):
    """Writes one point to InfluxDB so Grafana can graph it, regardless
    of whether it breaches a threshold. This is what backs the Grafana
    box in the diagram."""
    global _influx_down_until
    try:
        store.record_metric(device["id"], store.DEVICE_SCOPE, metric, float(value))
    except Exception:
        pass
    if _time.monotonic() < _influx_down_until:      # Influx was unreachable a moment ago: don't stall the poll cycle
        return
    api = _get_influx()
    if not api:
        return
    try:
        from influxdb_client import Point
        point = (
            Point("network_metrics")
            .tag("device_id", device["id"])
            .tag("device_name", device["name"])
            .field(metric, float(value))
        )
        for k, v in (tags or {}).items():
            point = point.tag(k, v)
        api.write(bucket=INFLUX_BUCKET, record=point)
    except Exception as e:
        _influx_down_until = _time.monotonic() + INFLUX_COOLDOWN_S
        logger.warning(f"[pipeline] Failed to write metric {metric} for {device.get('name')}: {e} "
                       f"— pausing InfluxDB writes for {INFLUX_COOLDOWN_S}s")


def check_threshold(rule_id: str, value: float) -> bool:
    """Step: 'Check threshold (LOS, Link Down)'. Delegates to the existing
    rule engine (services/rules.py) so thresholds stay editable at runtime
    via /api/rules instead of being hardcoded here."""
    return rules.evaluate(rule_id, value)


def create_ticket(device: dict, rule_id: str, value: float) -> dict | None:
    """Step: 'Create Ticket in Database'. De-dupes via correlation.py so a
    metric that stays over threshold across poll cycles doesn't spawn a
    new ticket every cycle — it joins the existing open incident."""
    rule = rules.get_rule(rule_id)
    if rule is None:
        logger.warning(f"[pipeline] Unknown rule_id: {rule_id}")
        return None

    alert_type = rule["alert_type"]
    if store.alert_exists(device["id"], alert_type):
        return None  # already open — avoid duplicate tickets

    description = (
        f"{rule['label']}: {value}{rule['unit']} "
        f"(threshold {rule['comparator']} {rule['threshold']}{rule['unit']})"
    )

    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    rule["severity"],
        "type":        alert_type,
        "description": description,
        "status":      "new",
    })

    # correlation.raise_alert() already created the ticket (and sent the
    # notification) if this alert opened a new incident — do NOT add a second
    # one here. If the alert was a duplicate / joined an open incident there is
    # deliberately no new ticket, so return None.
    if alert.get("duplicate") or alert.get("suppressed"):
        return None
    ticket = store.get_open_ticket_for_alert(alert["id"])
    if ticket:
        logger.info(f"[pipeline] Ticket ready: {ticket['id']} ({alert_type} on {device['name']})")
    return ticket


def notify(device: dict, ticket: dict):
    """Step: 'Email/Teams Alert'. Delegates to services/notifier.py, which
    already implements SMTP + Teams webhook sending."""
    try:
        notifier.notify("ticket_created", ticket)
    except Exception as e:
        logger.warning(f"[pipeline] Notification failed for ticket {ticket['id']}: {e}")


def handle_metric(device: dict, rule_id: str, value: float):
    """Single entry point implementing the full diagram end to end.
    Call this from trap_listener.py, poller.py, or gnmi_telemetry.py
    whenever a new value comes in for a device.

        pipeline.handle_metric(device, "packet_loss", loss_pct)
        pipeline.handle_metric(device, "bandwidth_utilization", iface_util_pct)
    """
    rule = rules.get_rule(rule_id)
    metric_name = rule["metric"] if rule else rule_id

    # 1. Always graph it (feeds Grafana), threshold breach or not
    write_metric(device, metric_name, value)

    # 2. Check threshold (LOS, Link Down, etc.)
    if not check_threshold(rule_id, value):
        return None

    # 3. Create ticket in database
    ticket = create_ticket(device, rule_id, value)
    if not ticket:
        return None  # deduped — already an open ticket for this condition

    # 4. Dashboard is automatic: ticket is now visible via GET /api/tickets
    #    (routes/tickets.py) and GET /api/alerts (routes/alerts.py)

    # 5. Email/Teams alert — already sent by correlation.raise_alert() when the
    #    ticket was created; sending again here would notify twice.
    return ticket
