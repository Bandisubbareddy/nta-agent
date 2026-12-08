"""
Runtime settings — editable from the dashboard's Settings tab
(GET/PATCH /api/settings) without restarting the backend.

Defaults come from environment variables (so existing .env files keep
working); anything the operator changes in the UI is saved to
instance/settings.json and wins over the env default on the next boot.
"""
import json
import os
import threading

_lock = threading.Lock()
_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "instance", "settings.json")

# key -> (default, min, max, type)
_SCHEMA = {
    # A resolved issue that fires again within this many seconds REOPENS its
    # old ticket instead of creating a new one (link flapping etc.). 0 = off.
    "reopen_window_seconds":        (int(os.getenv("REOPEN_WINDOW_SECONDS", "1800")), 0, 604800, int),
    # Alerts on the same / LLDP-adjacent device within this many seconds of the
    # incident's last activity are grouped into one incident.
    "correlation_window_seconds":   (int(os.getenv("CORRELATION_WINDOW_SECONDS", "300")), 30, 86400, int),
    # true  = every alarm gets its OWN ticket (and its own assignee) -- what the Alarms list shows is what the
    #         Tickets tab shows.
    # false = alarms on the same / adjacent device are grouped into one incident with ONE shared ticket.
    "ticket_per_alarm":             (os.getenv("TICKET_PER_ALARM", "true").lower() == "true", None, None, bool),
    # Send an email/Teams message when a recurring issue reopens a ticket.
    "notify_on_reopen":             (os.getenv("NOTIFY_ON_REOPEN", "true").lower() == "true", None, None, bool),
    # Which severities are emailed / posted to Teams.
    "notify_severities":            (os.getenv("NOTIFY_SEVERITIES", "P1,P2"), None, None, str),
    # Which status filter the Tickets tab opens with.
    "default_ticket_view":          ("all", None, None, str),
    # Alert types that must never raise an alarm / ticket / notification (shell
    # wildcards, comma separated, case-insensitive). Empty = suppress nothing.
    # See services/alert_policy.py.
    "suppressed_alert_types":       (os.getenv("SUPPRESSED_ALERT_TYPES",
                                               "*Session Down*,Optical Tx Laser Off*,SSH Unreachable*,"
                                               "SSH Unavailable*,Monitoring Check Failed*"), None, None, str),
}
_ENUMS = {"default_ticket_view": {"all", "open", "in-progress", "resolved"}}

_values: dict = {}


def _load():
    _values.update({k: v[0] for k, v in _SCHEMA.items()})
    try:
        with open(_PATH) as f:
            saved = json.load(f)
        for k, v in saved.items():
            if k in _SCHEMA:
                _values[k] = v
    except FileNotFoundError:
        pass
    except Exception as e:  # corrupt file must never stop the app booting
        print(f"[SETTINGS] Could not read {_PATH}: {e}")


_load()


def get_all() -> dict:
    with _lock:
        return dict(_values)


def get(key: str):
    with _lock:
        return _values[key]


def update(changes: dict) -> tuple:
    """Validate + apply. Returns (settings, error)."""
    clean = {}
    for key, raw in (changes or {}).items():
        if key not in _SCHEMA:
            return None, f"Unknown setting: {key}"
        _, lo, hi, typ = _SCHEMA[key]
        try:
            if typ is bool:
                if isinstance(raw, str):
                    raw = raw.lower() == "true"
                val = bool(raw)
            elif typ is int:
                val = int(raw)
                if lo is not None and val < lo or hi is not None and val > hi:
                    return None, f"{key} must be between {lo} and {hi}"
            else:
                val = str(raw).strip()
        except (TypeError, ValueError):
            return None, f"{key} has an invalid value"
        if key == "notify_severities":
            parts = [p.strip().upper() for p in val.split(",") if p.strip()]
            if not parts or any(p not in ("P1", "P2", "P3", "P4") for p in parts):
                return None, "notify_severities must be a list like P1,P2"
            val = ",".join(dict.fromkeys(parts))
        if key == "suppressed_alert_types":
            parts = [p.strip() for p in val.replace("\n", ",").replace(";", ",").split(",") if p.strip()]
            if len(parts) > 100 or any(len(p) > 80 for p in parts):
                return None, "suppressed_alert_types: at most 100 patterns of 80 characters"
            val = ",".join(dict.fromkeys(parts))
        if key in _ENUMS and val not in _ENUMS[key]:
            return None, f"{key} must be one of: {', '.join(sorted(_ENUMS[key]))}"
        clean[key] = val
    with _lock:
        _values.update(clean)
        snapshot = dict(_values)
    # Notifier reads NOTIFY_SEVERITIES from the environment on every call.
    if "notify_severities" in clean:
        os.environ["NOTIFY_SEVERITIES"] = clean["notify_severities"]
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(_PATH, "w") as f:
            json.dump(snapshot, f, indent=2)
    except Exception as e:
        print(f"[SETTINGS] Could not save {_PATH}: {e}")
    return snapshot, None


# Apply a saved severity filter to the environment at import time too.
os.environ["NOTIFY_SEVERITIES"] = _values["notify_severities"]
