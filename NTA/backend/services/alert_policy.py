"""
Alert policy — decides which alert types are allowed to become alarms/tickets.

Why this exists
---------------
Lab / virtual / simulated devices (containerlab, EVE-NG, GNS3, vrnetlab ...) have
no real optics and often no stable SSH or routing sessions. Without a policy they
produce a constant stream of tickets such as "BGP Session Down", "Optical Tx Laser
Off" or "SSH Unreachable" that nobody can act on.

How it works
------------
Every collector (poller, health/routing cycle, syslog, SNMP traps, optical, drift,
the manual-alert API) raises alarms through ``correlation.raise_alert()``. That
function asks :func:`check` first, so a suppressed type can never create an alarm,
a ticket, a notification, an SMS or an incident — whichever collector it came from.

Rules (patterns are case-insensitive shell wildcards, matched against the alert
type and sub-type, e.g. ``*Session Down*`` matches "BGP Session Down"):

  1. Global list   — ``SUPPRESSED_ALERT_TYPES`` env var (default below), editable at
                     runtime in Settings -> ``suppressed_alert_types`` (no restart).
  2. Per device    — ``simulated: true`` in devices.yaml drops the extra patterns in
                     ``SIMULATED_SUPPRESSED_TYPES`` for that device only.
  3. Allow-list    — ``ALLOWED_ALERT_TYPES`` always wins over the two rules above.

Set ``ALERT_POLICY_ENABLED=false`` to switch the whole policy off.
"""
import os
import re
import time
import logging
import threading
from fnmatch import fnmatchcase

log = logging.getLogger("nta.alert_policy")

# What the operator reported as unwanted noise on non-real devices:
#   "session down"  -> BGP / LDP / BFD / ... Session Down
#   "optical laser off" -> Optical Tx Laser Off
#   "ssh unreachable"   -> SSH Unreachable (+ its SNMP-fallback notice and the
#                          generic "Monitoring Check Failed" that SSH failures produce)
DEFAULT_SUPPRESSED = (
    "*Session Down*,"
    "Optical Tx Laser Off*,"
    "SSH Unreachable*,"
    "SSH Unavailable*,"
    "Monitoring Check Failed*"
)

# Extra patterns that apply only to devices flagged `simulated: true`.
DEFAULT_SIMULATED = (
    "Optical*,Transceiver*,Fibre*,"
    "SSH*,Monitoring Check Failed*,Device Unreachable*,"
    "*Session Down*,*Session Flap*"
)

_lock = threading.Lock()
_counts: dict = {}            # (device_name, alert_type) -> {"n": int, "first": ts, "last": ts, "reason": str}
_logged: dict = {}            # (device_name, alert_type) -> ts of last log line
_LOG_EVERY_S = 3600           # one log line per device+type per hour, not one per poll


def _split(raw) -> list:
    if isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        items = re.split(r"[,\n;]", str(raw or ""))
    return [p.strip().lower() for p in items if p and p.strip()]


def enabled() -> bool:
    return os.getenv("ALERT_POLICY_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def global_patterns() -> list:
    """Runtime setting (Settings tab) wins; env var is the default."""
    try:
        from services import settings
        raw = settings.get("suppressed_alert_types")
    except Exception:
        raw = os.getenv("SUPPRESSED_ALERT_TYPES", DEFAULT_SUPPRESSED)
    return _split(raw)


def simulated_patterns() -> list:
    return _split(os.getenv("SIMULATED_SUPPRESSED_TYPES", DEFAULT_SIMULATED))


def allowed_patterns() -> list:
    return _split(os.getenv("ALLOWED_ALERT_TYPES", ""))


def _matches(patterns: list, *names) -> str | None:
    for name in names:
        n = (name or "").strip().lower()
        if not n:
            continue
        for p in patterns:
            if fnmatchcase(n, p):
                return p
    return None


def _is_simulated(device) -> bool:
    return bool(device) and str(device.get("simulated", "")).strip().lower() in ("1", "true", "yes", "on")


def is_simulated(device) -> bool:
    return _is_simulated(device)


def check(alert_type: str, subtype: str = "", device: dict | None = None) -> str | None:
    """Return the reason (matching pattern) if this alert must be dropped, else None."""
    if not enabled():
        return None
    names = (alert_type, subtype)
    if _matches(allowed_patterns(), *names):
        return None
    hit = _matches(global_patterns(), *names)
    if hit:
        return f"suppressed by policy ({hit})"
    if _is_simulated(device):
        hit = _matches(simulated_patterns(), *names)
        if hit:
            return f"device is marked simulated ({hit})"
    return None


def is_suppressed(device: dict | None, alert_type: str, subtype: str = "") -> bool:
    """Cheap pre-check for collectors, so they skip the work entirely."""
    return check(alert_type, subtype, device) is not None


def note(device_name: str, alert_type: str, reason: str):
    """Count a dropped alert (for the status API) and log it once per hour."""
    now = time.time()
    key = (device_name or "?", alert_type or "?")
    with _lock:
        rec = _counts.setdefault(key, {"n": 0, "first": now, "last": now, "reason": reason})
        rec["n"] += 1
        rec["last"] = now
        rec["reason"] = reason
        due = now - _logged.get(key, 0) >= _LOG_EVERY_S
        if due:
            _logged[key] = now
    if due:
        log.info("Alert dropped: %s on %s — %s", alert_type, device_name, reason)


def stats() -> dict:
    with _lock:
        rows = [{"device": k[0], "type": k[1], **v} for k, v in _counts.items()]
    rows.sort(key=lambda r: r["last"], reverse=True)
    return {
        "enabled": enabled(),
        "suppressed_types": global_patterns(),
        "simulated_types": simulated_patterns(),
        "allowed_types": allowed_patterns(),
        "dropped_total": sum(r["n"] for r in rows),
        "dropped": rows[:200],
    }


def reset_stats():
    with _lock:
        _counts.clear()
        _logged.clear()


def ticket_alert_type(ticket: dict) -> str:
    """Tickets are titled '<alert type> — <device>' (the diagnose fallback uses
    '<device> — <alert type>'); return the part that is the alert type."""
    parts = _title_parts(ticket)
    return parts[0] if parts else ""


def _title_parts(ticket: dict) -> list:
    title = (ticket.get("title") or "").strip()
    return [p.strip() for p in re.split(r"\s+[—-]\s+", title, maxsplit=1) if p.strip()]


def check_ticket(ticket: dict, device: dict | None = None) -> str | None:
    """Policy verdict for an existing ticket, whichever order its title uses."""
    for part in _title_parts(ticket):
        reason = check(part, "", device)
        if reason:
            return reason
    return None
