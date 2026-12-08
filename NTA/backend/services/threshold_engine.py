"""
The center box of the pipeline diagram:

    SNMP Trap / Telemetry  -->  Check threshold (LOS, Link Down)  -->  Create Ticket

Both the SNMP trap listener and the gNMI telemetry poller call
process_interface_event() below with a normalized (device, interface,
oper_status) triple. This is the single place that decides whether a
condition is alert-worthy, and the single place tickets get created,
so both monitoring sources behave identically.
"""
import logging

from db import db
from models import Alert, Ticket
from services import influx_writer, notifier, netmiko_diagnostics

log = logging.getLogger("nta.threshold")


def process_interface_event(app_config, device, interface, oper_status, source, raw_data=""):
    """
    device: models.Device
    interface: interface name, e.g. "GigabitEthernet0/1"
    oper_status: normalized status string: "up" | "down" | "lowerLayerDown" | "los"
    source: "snmp_trap" | "gnmi_telemetry"
    """
    # Always record the sample for graphing, regardless of alert status.
    influx_writer.write_interface_status(app_config, device.name, interface, oper_status, source)

    if oper_status not in app_config["ALERTING_OPER_STATES"]:
        return None  # healthy state, nothing to do

    alert_type = "los" if oper_status == "los" else "link_down"
    message = f"{interface} on {device.name} reported {oper_status} via {source}"
    log.warning(message)

    alert = Alert(
        device_id=device.id,
        source=source,
        interface=interface,
        alert_type=alert_type,
        severity="critical",
        message=message,
        raw_data=str(raw_data)[:4000],
    )
    db.session.add(alert)
    db.session.commit()

    ticket = Ticket(
        alert_id=alert.id,
        device_id=device.id,
        title=f"{device.name} — {interface} {alert_type.replace('_', ' ')}",
        status="open",
        severity="critical",
    )
    db.session.add(ticket)
    db.session.commit()

    # Best-effort auto-diagnosis via Netmiko, so the ticket already has
    # context by the time someone on the dashboard opens it.
    try:
        ticket.diagnosis = netmiko_diagnostics.run_diagnostics(device, interface)
        db.session.commit()
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Auto-diagnosis failed for ticket #%s: %s", ticket.id, exc)

    # Dashboard + Grafana already reflect this via Influx/DB; fire the
    # remaining leg of the diagram: Email/Teams alert.
    ticket.notified_email = notifier.send_email_alert(app_config, ticket, device, alert)
    ticket.notified_teams = notifier.send_teams_alert(app_config, ticket, device, alert)
    db.session.commit()

    return ticket
