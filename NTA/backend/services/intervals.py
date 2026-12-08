"""One timer for every device check.

Set CHECK_INTERVAL=<seconds> in backend/.env and reachability polling, health (CPU/memory),
routing (BGP/OSPF/LLDP), optical and topology checks all run on that one timer.
Leave it unset to keep the separate per-check settings (POLL_INTERVAL, HEALTH_INTERVAL,
ROUTING_INTERVAL, OPTICAL_POLL_INTERVAL, TOPOLOGY_POLL_INTERVAL).
"""
import os

MIN_SECONDS = 5


def _int(name, default):
    try:
        return max(MIN_SECONDS, int(float(os.getenv(name, default))))
    except (TypeError, ValueError):
        return int(default)


def one_timer():
    """The single shared interval in seconds, or None when not set."""
    raw = (os.getenv("CHECK_INTERVAL") or "").strip()
    if not raw:
        return None
    try:
        return max(MIN_SECONDS, int(float(raw)))
    except ValueError:
        return None


def get(name, default, heavy=False):
    """Interval for one check. `heavy` checks (topology discovery) never go below 60 s."""
    shared = one_timer()
    if shared:
        return max(60, shared) if heavy else shared
    return _int(name, default)
