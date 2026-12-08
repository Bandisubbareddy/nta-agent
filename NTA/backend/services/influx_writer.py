"""
Writes interface/telemetry points into InfluxDB so Grafana can graph
them. Every SNMP trap and every gNMI sample lands here.
"""
import logging
import os
import time
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

log = logging.getLogger("nta.influx")

_client = None
_write_api = None


def init_influx(app_config):
    """Call once at startup with the Flask app's config object."""
    global _client, _write_api
    try:
        _client = InfluxDBClient(
            url=app_config["INFLUXDB_URL"],
            token=app_config["INFLUXDB_TOKEN"],
            org=app_config["INFLUXDB_ORG"],
            timeout=int(os.getenv("INFLUX_TIMEOUT_MS", "2000")),
        )
        _write_api = _client.write_api(write_options=SYNCHRONOUS)
        _bucket = app_config["INFLUXDB_BUCKET"]
        log.info("InfluxDB client initialized (%s / %s)", app_config["INFLUXDB_URL"], _bucket)
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("InfluxDB not reachable at startup (%s). Points will be dropped "
                    "with a warning until it is available.", exc)
    return _write_api


_bucket = None
_down_until = 0.0


def write_interface_status(app_config, device_name, interface, oper_status, source):
    """Write a single interface-status sample. Non-fatal if Influx is down."""
    global _write_api, _down_until
    if time.monotonic() < _down_until:           # recently failed: don't block the caller
        return
    if _write_api is None:
        init_influx(app_config)
        if _write_api is None:
            return
    try:
        point = (
            Point("interface_status")
            .tag("device", device_name)
            .tag("interface", interface)
            .tag("source", source)
            .field("oper_status", oper_status)
            .field("up", 0 if oper_status in ("down", "lowerLayerDown", "los") else 1)
        )
        _write_api.write(bucket=app_config["INFLUXDB_BUCKET"], record=point)
    except Exception as exc:  # pragma: no cover - infra dependent
        _down_until = time.monotonic() + int(os.getenv("INFLUX_COOLDOWN_SECONDS", "60"))
        log.warning("Failed writing point to InfluxDB: %s (pausing writes)", exc)
