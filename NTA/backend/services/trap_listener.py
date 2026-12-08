"""
SNMP Trap Listener — services/trap_listener.py

Receives SNMPv1/v2c traps (unsolicited notifications) so that events a
device pushes out on its own — link flaps between poll cycles, cold/warm
restarts, authentication failures against the SNMP agent itself, vendor
enterprise traps for hardware faults — raise a ticket instead of waiting
for (or being missed by) the next poll.

This is a best-effort *complement* to the poller, not a replacement:
traps can be dropped in transit (SNMP is UDP, no delivery guarantee),
so the polling-based checks in services/poller.py and services/health.py
remain the source of truth for current state.

Default port is 1162 (not 162) so the process doesn't need root. Point
devices' trap destination at this host/port, e.g. on IOS:
    snmp-server host <this-ip> version 2c public udp-port 1162

Set SNMP_TRAP_PORT=162 (and run with appropriate privileges) if devices
can't be reconfigured to send traps to a nonstandard port.
"""
import os
import threading
import asyncio

import store
from services import correlation, alert_policy

SNMP_TRAP_PORT = int(os.getenv("SNMP_TRAP_PORT", "1162"))
SNMP_TRAP_BIND = os.getenv("SNMP_TRAP_BIND", "0.0.0.0")
SNMP_TRAP_COMMUNITY = os.getenv("SNMP_TRAP_COMMUNITY", "public")

_broadcast_fn = None
_thread = None
_engine = None

# Well-known generic-trap OIDs (SNMPv2-MIB / IF-MIB)
_TRAP_OID_MAP = {
    "1.3.6.1.6.3.1.1.5.1": ("Device Cold Start", "P2", "Device performed a cold restart (snmpTrap: coldStart)."),
    "1.3.6.1.6.3.1.1.5.2": ("Device Warm Start", "P3", "Device performed a warm restart (snmpTrap: warmStart)."),
    "1.3.6.1.6.3.1.1.5.3": ("SNMP Link Down",    "P1", "Interface reported linkDown via SNMP trap."),
    "1.3.6.1.6.3.1.1.5.4": ("SNMP Link Up",      None, "Interface reported linkUp via SNMP trap."),
    "1.3.6.1.6.3.1.1.5.5": ("SNMP Auth Failure",  "P2", "SNMP authenticationFailure trap — a request used a bad community string/credentials."),
}

SNMP_TRAP_OID = "1.3.6.1.6.3.1.1.4.1.0"   # snmpTrapOID.0


def set_broadcast(fn):
    global _broadcast_fn
    _broadcast_fn = fn


def _emit(event_type: str, data: dict):
    # A policy-suppressed alert has no id and was never stored: don't show it live.
    if event_type == "alert:new" and (not data or data.get("suppressed")):
        return
    if _broadcast_fn:
        _broadcast_fn(event_type, data)


def _raise_alert(device: dict, alert_type: str, severity: str, description: str):
    if alert_policy.is_suppressed(device, alert_type):
        return
    dedupe_key = alert_type
    if store.alert_exists(device["id"], dedupe_key):
        return
    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    severity,
        "type":        alert_type,
        "description": description,
        "status":      "new",
    })
    print(f"[TRAP] 🚨 Alert: [{severity}] {device['name']} — {alert_type}")
    _emit("alert:new", alert)


def _resolve_linkup(device: dict):
    for alert in store.get_all_alerts():
        if (alert["device_id"] == device["id"]
                and alert["type"] == "SNMP Link Down"
                and alert["status"] != "resolved"):
            store.resolve_alert(alert["id"])
            _emit("alert:resolved", {"id": alert["id"]})


def _handle_trap(source_ip: str, var_binds: list):
    device = store.get_device_by_ip(source_ip)
    if not device:
        return

    trap_oid = None
    for name, val in var_binds:
        if str(name) == SNMP_TRAP_OID:
            trap_oid = str(val)
            break

    if not trap_oid or trap_oid not in _TRAP_OID_MAP:
        # Unrecognized / vendor-enterprise trap — still worth surfacing,
        # generically, rather than silently dropping it.
        _raise_alert(
            device, "SNMP Trap Received", "P3",
            f"Unrecognized SNMP trap from {device['name']} ({source_ip}): "
            f"{trap_oid or 'no trap OID present'}."
        )
        return

    alert_type, severity, description = _TRAP_OID_MAP[trap_oid]
    if severity is None:
        # linkUp is a clear signal, not an alert
        _resolve_linkup(device)
        return
    _raise_alert(device, alert_type, severity, f"{description} (from {device['name']}, {source_ip})")


def _cb_fun(snmp_engine, state_reference, context_engine_id, context_name, var_binds, cb_ctx):
    from pysnmp.carrier.asyncio.dgram.udp import UdpAsyncioTransport  # noqa: F401
    try:
        exec_ctx = snmp_engine.observer.get_execution_context(
            "rfc3412.receiveMessage:request"
        )
        source_ip = exec_ctx.get("transportAddress", ("unknown",))[0]
    except Exception:
        source_ip = "unknown"

    try:
        _handle_trap(source_ip, [(name, val) for name, val in var_binds])
    except Exception as e:
        print(f"[TRAP] Failed to process trap from {source_ip}: {e}")


def _run_receiver():
    try:
        from pysnmp.entity import engine, config
        from pysnmp.carrier.asyncio.dgram import udp
        from pysnmp.entity.rfc3413 import ntfrcv
    except ImportError as e:
        print(f"[TRAP] pysnmp not available ({e}) — SNMP trap listener disabled.")
        return

    global _engine
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    snmp_engine = engine.SnmpEngine()
    _engine = snmp_engine

    try:
        transport = udp.UdpAsyncioTransport().open_server_mode((SNMP_TRAP_BIND, SNMP_TRAP_PORT))
        config.add_transport(snmp_engine, udp.DOMAIN_NAME, transport)
    except OSError as e:
        print(f"[TRAP] ⚠️  Could not bind {SNMP_TRAP_BIND}:{SNMP_TRAP_PORT} — {e}. "
              f"SNMP trap listener disabled.")
        return

    config.add_v1_system(snmp_engine, "trap-receiver-area", SNMP_TRAP_COMMUNITY)

    ntfrcv.NotificationReceiver(snmp_engine, _cb_fun)

    print(f"[TRAP] Listening for SNMP traps on {SNMP_TRAP_BIND}:{SNMP_TRAP_PORT} "
          f"(community={SNMP_TRAP_COMMUNITY})")

    snmp_engine.open_dispatcher()
    try:
        loop.run_forever()
    except Exception as e:
        print(f"[TRAP] Receiver stopped: {e}")


def start_trap_listener(broadcast_fn=None):
    global _thread
    if broadcast_fn:
        set_broadcast(broadcast_fn)
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=_run_receiver, daemon=True)
    _thread.start()


def stop_trap_listener():
    global _engine
    if _engine:
        try:
            _engine.close_dispatcher()
        except Exception:
            pass