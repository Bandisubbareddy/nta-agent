"""
gNMI telemetry poller using pygnmi. For each device in the inventory,
periodically GETs /interfaces/interface/state/oper-status for every
interface and feeds normalized results into the same threshold
engine the SNMP trap listener uses.

A true gNMI SUBSCRIBE stream (push telemetry) is the production-grade
approach and pygnmi supports it (client.subscribe_stream); this poller
uses GET on an interval instead, which is simpler to run against a mix
of real and lab/sandbox devices that may not have telemetry sensor
groups configured. Swap in .subscribe_stream(...) for true streaming
telemetry once your devices are provisioned for it.
"""
import logging
import threading
import time

from pygnmi.client import gNMIclient

log = logging.getLogger("nta.gnmi")

INTERFACES_PATH = "/interfaces/interface[name=*]/state/oper-status"


def _poll_device(flask_app, device):
    from services.threshold_engine import process_interface_event

    try:
        with gNMIclient(
            target=(device.ip, device.gnmi_port),
            username=device.ssh_username,
            password=device.ssh_password,
            insecure=True,
            timeout=10,
        ) as gc:
            result = gc.get(path=[INTERFACES_PATH], encoding="json_ietf")
    except Exception as exc:  # pragma: no cover - infra dependent
        log.debug("gNMI poll failed for %s (%s): %s", device.name, device.ip, exc)
        return

    notifications = result.get("notification", [])
    for notif in notifications:
        for update in notif.get("update", []):
            path = update.get("path", "")
            value = update.get("val", "")
            # Extract interface name out of the gNMI path, e.g.
            # .../interface[name=GigabitEthernet0/1]/state/oper-status
            interface = "unknown"
            if "name=" in path:
                try:
                    interface = path.split("name=")[1].split("]")[0]
                except IndexError:
                    pass

            oper_status = str(value).lower()
            if "down" in oper_status:
                oper_status = "down"
            elif "up" in oper_status:
                oper_status = "up"

            with flask_app.app_context():
                process_interface_event(
                    flask_app.config,
                    device,
                    interface,
                    oper_status,
                    source="gnmi_telemetry",
                    raw_data=update,
                )


def start_gnmi_poller(flask_app):
    """Starts a background thread that polls every device on an interval."""

    def _run():
        interval = flask_app.config["GNMI_POLL_INTERVAL_SECONDS"]
        log.info("gNMI telemetry poller started (interval=%ss)", interval)
        while True:
            with flask_app.app_context():
                from models import Device
                devices = Device.query.all()
            for device in devices:
                _poll_device(flask_app, device)
            time.sleep(interval)

    thread = threading.Thread(target=_run, daemon=True, name="gnmi-telemetry-poller")
    thread.start()
    return thread
