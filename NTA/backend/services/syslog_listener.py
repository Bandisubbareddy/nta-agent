"""
Syslog Listener — services/syslog_listener.py

Lightweight UDP syslog receiver. Devices can be pointed at this host
(`logging host <this-ip> port <SYSLOG_PORT>` on Cisco, or the JunOS/NX-OS
equivalent) so that events which never show up via SSH polling — auth
failures, ACL denies, hardware traps the device only logs rather than
exposes via SNMP — still raise a ticket.

Not a full RFC 3164/5424 parser: this extracts just enough (PRI severity,
the %FACILITY-SEVERITY-MNEMONIC tag Cisco/Arista use, and the free-text
message) to classify and de-dupe. Anything it can't parse is logged but
not alerted on, so malformed input never crashes the listener.

Default port is 5514 (not 514) so the process doesn't need root/CAP_NET_BIND_SERVICE.
Set SYSLOG_PORT=514 (and run with appropriate privileges) to receive from
devices that can't be reconfigured to log to a nonstandard port.
"""
import os
import re
import socket
import threading
from datetime import datetime

import store
from services import correlation, alert_policy

SYSLOG_PORT = int(os.getenv("SYSLOG_PORT", "5514"))
SYSLOG_BIND = os.getenv("SYSLOG_BIND", "0.0.0.0")

# Only alert on messages at or below this syslog severity (0=emergency .. 7=debug).
# Default 5 (notice) catches emergency/alert/critical/error/warning/notice,
# skips info/debug noise.
ALERT_SEVERITY_THRESHOLD = int(os.getenv("SYSLOG_ALERT_SEVERITY_THRESHOLD", "5"))

_broadcast_fn = None
_sock = None
_thread = None
_stop = threading.Event()

_PRI_RE = re.compile(r"^<(\d+)>")
# Cisco/Arista style: "%FACILITY-SEVERITY-MNEMONIC: message"
_TAG_RE = re.compile(r"%([A-Z0-9_]+)-(\d)-([A-Z0-9_]+):\s*(.*)")


def set_broadcast(fn):
    global _broadcast_fn
    _broadcast_fn = fn


def _emit(event_type: str, data: dict):
    # A policy-suppressed alert has no id and was never stored: don't show it live.
    if event_type == "alert:new" and (not data or data.get("suppressed")):
        return
    if _broadcast_fn:
        _broadcast_fn(event_type, data)


def _raise_alert(device: dict, alert_type: str, severity: str, description: str, dedupe_key: str):
    if alert_policy.is_suppressed(device, alert_type, dedupe_key):
        return
    if store.alert_exists(device["id"], dedupe_key):
        return
    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    severity,
        "type":        alert_type,
        "subtype":     dedupe_key,
        "description": description,
        "status":      "new",
    })
    print(f"[SYSLOG] 🚨 Alert: [{severity}] {device['name']} — {alert_type}")
    _emit("alert:new", alert)


# Routing events that must raise a ticket immediately, whatever their syslog severity.
# Alert types match services/health.py so syslog + polling dedupe into ONE ticket.
_ROUTING_PATTERNS = [
    ("OSPF Neighbor Flap", "P2",
     re.compile(r"ospf.*(to down|from \w+ to (down|init|exstart)|nbrdown|neighbor down|dead timer)", re.I)),
    ("BGP Session Down", "P1",
     re.compile(r"bgp.*(\bdown\b|established to (idle|active|connect)|hold.?timer|notification)", re.I)),
    # Order matters: an OSPF/BGP line that says "BFD node down" must stay OSPF/BGP,
    # so the generic BFD pattern is last among the routing ones.
    ("IS-IS Adjacency Down", "P2",
     re.compile(r"(isis|is-is|clns).*(adj\w*.*\bdown\b|adjdown|lost .*adjacency|adjacency.*(lost|removed))", re.I)),
    ("LDP Session Down", "P2",
     re.compile(r"ldp.*((nbr|neighbor|session|peer).*(down|lost|closed|expired|reset)|nbrdown|sessiondown|nbr_change.*down)", re.I)),
    ("BFD Session Down", "P2",
     re.compile(r"bfd.*(session.*down|state_up_to_down|session_state_down|sess_down|neighbor.*down|\bdown\b)", re.I)),
    ("LLDP Neighbor Lost", "P3",
     re.compile(r"lldp.*(neighbor.*(down|delet|remov|lost|expire|timeout)|neighbor_down)", re.I)),
]


def _routing_event(text: str):
    for alert_type, sev, rx in _ROUTING_PATTERNS:
        if rx.search(text):
            return alert_type, sev
    return None


def _raise_routing_alert(device: dict, alert_type: str, severity: str, description: str):
    if alert_policy.is_suppressed(device, alert_type):
        return
    if store.alert_exists(device["id"], alert_type):
        return
    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    severity,
        "type":        alert_type,
        "description": description,
        "status":      "new",
    })
    print(f"[SYSLOG] 🚨 Routing alert: [{severity}] {device['name']} — {alert_type}")
    _emit("alert:new", alert)


def _classify(cisco_severity: int, mnemonic: str) -> tuple[str, str] | None:
    """Returns (alert_type, our_severity) or None if this message shouldn't
    raise an alert."""
    if cisco_severity <= 2:      # emergency/alert/critical
        return "Syslog Critical Event", "P1"
    if cisco_severity == 3:      # error
        return "Syslog Error Event", "P2"
    if cisco_severity <= ALERT_SEVERITY_THRESHOLD:   # warning/notice
        return "Syslog Warning Event", "P3"
    return None


def _handle_message(raw: str, source_ip: str):
    device = store.get_device_by_ip(source_ip)
    if not device:
        return   # message from an unmonitored host — ignore

    pri_m = _PRI_RE.match(raw)
    pri = int(pri_m.group(1)) if pri_m else 189   # default local7.notice
    cisco_severity = pri % 8
    rest = raw[pri_m.end():] if pri_m else raw

    tag_m = _TAG_RE.search(rest)
    if tag_m:
        facility, sev_digit, mnemonic, message = tag_m.groups()
        try:
            cisco_severity = min(cisco_severity, int(sev_digit))
        except ValueError:
            pass
    else:
        mnemonic, message = "", rest.strip()

    routing = _routing_event(rest)
    if routing:
        _raise_routing_alert(device, routing[0], routing[1],
                             f"Syslog from {device['name']} ({source_ip}): {message[:300]}")
        return

    classification = _classify(cisco_severity, mnemonic)
    if not classification:
        return
    alert_type, our_severity = classification
    dedupe_key = f"{alert_type}:{mnemonic or 'generic'}"
    _raise_alert(
        device, alert_type, our_severity,
        f"Syslog from {device['name']} ({source_ip}): {message[:300]}",
        dedupe_key,
    )


def _listen_loop():
    global _sock
    _sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    _sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        _sock.bind((SYSLOG_BIND, SYSLOG_PORT))
    except OSError as e:
        print(f"[SYSLOG] ⚠️  Could not bind {SYSLOG_BIND}:{SYSLOG_PORT} — {e}. "
              f"Syslog alerting disabled.")
        return
    _sock.settimeout(1.0)
    print(f"[SYSLOG] Listening on {SYSLOG_BIND}:{SYSLOG_PORT}")

    while not _stop.is_set():
        try:
            data, (source_ip, _port) = _sock.recvfrom(8192)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            _handle_message(data.decode("utf-8", errors="replace"), source_ip)
        except Exception as e:
            print(f"[SYSLOG] Failed to process message from {source_ip}: {e}")

    _sock.close()


def start_syslog_listener(broadcast_fn=None):
    global _thread
    if broadcast_fn:
        set_broadcast(broadcast_fn)
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_listen_loop, daemon=True)
    _thread.start()


def stop_syslog_listener():
    _stop.set()
    if _sock:
        try:
            _sock.close()
        except Exception:
            pass