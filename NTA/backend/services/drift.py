"""
Config Drift / Compliance Checker — services/drift.py

Periodically pulls `show running-config` from each device and diffs it
against a stored golden baseline.  Any unexpected change raises a
"Config Drift" alert via the normal alert/SSE pipeline.

Design:
  - Baselines live in _baselines (in-memory) and are persisted to
    baselines/<device_id>.cfg on disk so they survive restarts.
  - Drift history lives in _drift_history per device (ring buffer).
  - The diff engine normalises config lines before comparing so minor
    whitespace/ordering noise doesn't create false positives.
  - Runs as a background job via APScheduler alongside the existing poller.
"""

import os
import re
import difflib
import threading
from datetime import datetime
from collections import deque

import store
from services import correlation
from services.ssh import run_command_fresh

# ── Config ─────────────────────────────────────────────────────────────────────

DRIFT_INTERVAL   = int(os.getenv("DRIFT_INTERVAL",   "300"))   # seconds between checks
BASELINE_DIR     = os.getenv("BASELINE_DIR", os.path.join(os.path.dirname(__file__), "..", "baselines"))
MAX_DRIFT_HISTORY = 50   # per device

_broadcast_fn = None
_baselines: dict    = {}   # device_id -> normalised config text
_drift_history: dict = {}  # device_id -> deque of drift records
_lock = threading.Lock()

os.makedirs(BASELINE_DIR, exist_ok=True)


def set_broadcast(fn):
    global _broadcast_fn
    _broadcast_fn = fn


def _emit(event_type: str, data: dict):
    if _broadcast_fn:
        _broadcast_fn(event_type, data)


# ── Show-running command per OS ────────────────────────────────────────────────

def _show_running_cmd(device: dict) -> str:
    """ONE command per platform. Netmiko already disables paging when it logs
    in, and send_command() only accepts a single command — sending
    'terminal length 0\\nshow running-config' as one string breaks prompt
    detection and shows up as 'Socket is closed'."""
    dt = (device.get("device_type") or "cisco_ios").lower()
    if "junos" in dt or "juniper" in dt:
        return "show configuration | display set"
    if "nokia" in dt or "srl" in dt:
        return "info flat"
    return "show running-config"   # IOS / IOS-XE / IOS-XR / NX-OS / Arista EOS


def fetch_running_config(device: dict) -> str:
    """Pull the running config over a dedicated SSH session (large output,
    so it must not share the pooled session with the pollers)."""
    return run_command_fresh(device, _show_running_cmd(device))


# ── Normalisation ──────────────────────────────────────────────────────────────

# Lines that are volatile / meaningless to compare
_IGNORE_PATTERNS = [
    re.compile(r"^\s*!.*$"),                         # IOS comments
    re.compile(r"^Building configuration.*$"),
    re.compile(r"^Current configuration.*$"),
    re.compile(r"^\s*Last configuration change.*$"),
    re.compile(r"^\s*NVRAM config.*$"),
    re.compile(r"^\s*version \d"),                   # NX-OS version header
    re.compile(r"^\s*ntp clock-period"),             # always drifts
    re.compile(r"^\s*#.*$"),                         # JunOS comments
    re.compile(r"^## Last commit.*$"),               # JunOS commit timestamp
    # IOS-XR prints the current time as the first line of every
    # `show running-config` ("Tue Sep 29 10:37:59.843 UTC") -- it changes on
    # every pull and was being reported as a 2-line drift.
    re.compile(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{1,2}:\d{2}:\d{2}(\.\d+)?(\s+\S+)?(\s+\d{4})?$"),
    re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}.*$"),   # ISO timestamps (SR Linux etc.)
    re.compile(r"^!! Last configuration change.*$"),
    re.compile(r"^RP/\d+/.*[#>]\s*$"),                # stray IOS-XR prompt lines
    re.compile(r"^Building configuration.*$"),
    re.compile(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\w{3}\s+\d+.*UTC$"),
]


def _is_ignored(line: str) -> bool:
    return any(p.match(line.strip()) for p in _IGNORE_PATTERNS)


def _normalise(raw: str) -> list[str]:
    """Return a sorted, deduplicated list of meaningful config lines."""
    lines = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(p.match(stripped) for p in _IGNORE_PATTERNS):
            continue
        # Collapse multiple spaces → single space
        stripped = re.sub(r"\s+", " ", stripped)
        lines.append(stripped)
    # Sorting makes the diff stable regardless of section ordering
    return sorted(set(lines))


# ── Baseline persistence ───────────────────────────────────────────────────────

def _baseline_path(device_id: str) -> str:
    return os.path.join(BASELINE_DIR, f"{device_id}.cfg")


def _load_baseline_from_disk(device_id: str) -> list[str] | None:
    path = _baseline_path(device_id)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return [l.rstrip() for l in f if l.strip()]


def _save_baseline_to_disk(device_id: str, lines: list[str]):
    with open(_baseline_path(device_id), "w") as f:
        f.write("\n".join(lines))


# ── Public baseline API ────────────────────────────────────────────────────────

def set_baseline(device_id: str, raw_config: str) -> dict:
    """Normalise raw config text and store it as the golden baseline."""
    lines = _normalise(raw_config)
    with _lock:
        _baselines[device_id] = lines
    _save_baseline_to_disk(device_id, lines)
    store.set_baseline_meta(device_id, {
        "captured_at": datetime.utcnow().isoformat(),
        "line_count":  len(lines),
    })
    return {"line_count": len(lines), "captured_at": datetime.utcnow().isoformat()}


def get_baseline(device_id: str) -> list[str] | None:
    """Return in-memory baseline, loading from disk if needed."""
    with _lock:
        if device_id not in _baselines:
            from_disk = _load_baseline_from_disk(device_id)
            if from_disk:
                _baselines[device_id] = from_disk
        return _baselines.get(device_id)


def delete_baseline(device_id: str):
    with _lock:
        _baselines.pop(device_id, None)
    path = _baseline_path(device_id)
    if os.path.exists(path):
        os.remove(path)
    store.set_baseline_meta(device_id, None)


# ── Diff logic ────────────────────────────────────────────────────────────────

def _compute_diff(baseline: list[str], current: list[str]) -> dict:
    """
    Return a structured diff between baseline and current normalised lines.
    {
      added:   [lines present in current but not baseline]
      removed: [lines present in baseline but not current]
      unified: unified-diff string for display
    }
    """
    # Re-filter the stored baseline too, so baselines captured before a new
    # ignore-rule was added (e.g. one that contains a timestamp line) don't
    # need to be recaptured.
    baseline = [l for l in baseline if not _is_ignored(l)]
    current  = [l for l in current  if not _is_ignored(l)]
    baseline_set = set(baseline)
    current_set  = set(current)

    added   = sorted(current_set  - baseline_set)
    removed = sorted(baseline_set - current_set)

    unified = "\n".join(difflib.unified_diff(
        baseline, current,
        fromfile="baseline",
        tofile="running-config",
        lineterm="",
        n=3,
    ))

    return {
        "added":   added,
        "removed": removed,
        "unified": unified,
        "changed": len(added) + len(removed),
    }


# ── Drift history ─────────────────────────────────────────────────────────────

def get_drift_history(device_id: str) -> list:
    with _lock:
        buf = _drift_history.get(device_id)
        return list(buf) if buf else []


def _record_drift(device_id: str, record: dict):
    with _lock:
        if device_id not in _drift_history:
            _drift_history[device_id] = deque(maxlen=MAX_DRIFT_HISTORY)
        _drift_history[device_id].appendleft(record)   # newest first


# ── Core check ────────────────────────────────────────────────────────────────

def check_device(device: dict) -> dict | None:
    """
    Pull running-config, diff against baseline, raise alert on drift.
    Returns drift record dict, or None if no baseline / no SSH / no drift.
    """
    device_id = device["id"]
    baseline  = get_baseline(device_id)

    if baseline is None:
        return None   # No baseline captured yet — silently skip

    if not device.get("ssh_user"):
        return None   # No SSH creds

    # Pull running config via SSH
    try:
        raw    = fetch_running_config(device)
    except Exception as e:
        print(f"[DRIFT] SSH error on {device['name']}: {e}")
        return None

    current = _normalise(raw)
    diff    = _compute_diff(baseline, current)

    record = {
        "device_id":   device_id,
        "device_name": device["name"],
        "checked_at":  datetime.utcnow().isoformat(),
        "changed":     diff["changed"],
        "baseline_lines": len(baseline),
        "current_lines":  len(current),
        "added":       diff["added"],
        "removed":     diff["removed"],
        "unified":     diff["unified"],
        "status":      "clean" if diff["changed"] == 0 else "drift",
    }

    _record_drift(device_id, record)

    if diff["changed"] == 0:
        print(f"[DRIFT] ✅ {device['name']} — config clean")
        return record

    # ── Raise or update alert ─────────────────────────────────────────────
    print(f"[DRIFT] ⚠️  {device['name']} — {diff['changed']} line(s) changed")

    severity = "P2" if diff["changed"] > 5 else "P3"
    added_sample   = diff["added"][:3]
    removed_sample = diff["removed"][:3]

    desc_parts = [f"Config drift detected on {device['name']} ({diff['changed']} line change(s))."]
    if added_sample:
        desc_parts.append("Added: " + "; ".join(f"`{l}`" for l in added_sample) +
                          ("…" if len(diff["added"]) > 3 else ""))
    if removed_sample:
        desc_parts.append("Removed: " + "; ".join(f"`{l}`" for l in removed_sample) +
                          ("…" if len(diff["removed"]) > 3 else ""))

    # Avoid duplicate active alerts for the same device
    existing = next(
        (a for a in store.get_all_alerts()
         if a["device_id"] == device_id
         and a["type"] == "Config Drift"
         and a["status"] not in ("resolved",)),
        None,
    )

    if existing:
        # Update description with latest diff details
        store.update_alert_status(existing["id"], "new")
        existing["description"] = " ".join(desc_parts)
        _emit("alert:updated", existing)
    else:
        alert = correlation.raise_alert({
            "device_id":   device_id,
            "device_name": device["name"],
            "severity":    severity,
            "type":        "Config Drift",
            "description": " ".join(desc_parts),
            "status":      "new",
        })
        _emit("alert:new", alert)

    # Broadcast a richer drift event so the UI can update the compliance tab live
    _emit("drift:detected", {
        "device_id":   device_id,
        "device_name": device["name"],
        "changed":     diff["changed"],
        "added":       diff["added"][:10],
        "removed":     diff["removed"][:10],
        "checked_at":  record["checked_at"],
    })

    return record


# ── Scheduler entry point ─────────────────────────────────────────────────────

def run_drift_cycle():
    """Called by APScheduler — checks all SSH-capable devices."""
    devices = [d for d in store.get_all_devices() if d.get("ssh_user")]
    if not devices:
        return
    print(f"[DRIFT] Running compliance check on {len(devices)} device(s)")
    for device in devices:
        try:
            check_device(device)
        except Exception as e:
            print(f"[DRIFT] Unexpected error checking {device['name']}: {e}")
