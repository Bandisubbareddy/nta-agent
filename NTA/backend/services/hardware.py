"""
services/hardware.py — hardware / software facts for the device detail page.

Runs `show version` + inventory over the existing SSH pool (services/ssh.py),
parses what it can (model, serial, OS version, uptime, component list) and
also returns the raw text so nothing is hidden when a platform's output
doesn't match. Results are cached: hardware doesn't change minute to minute
and each collection costs two SSH round-trips.
"""
import re
import time
import threading

from services.ssh import run_command

CACHE_TTL = 600  # seconds
_cache: dict = {}          # device_id -> (timestamp, result)
_lock = threading.Lock()


def _is_junos(device):
    dt = (device.get("device_type") or "").lower()
    return "junos" in dt or "juniper" in dt


def _commands(device):
    if _is_junos(device):
        return "show version", "show chassis hardware"
    return "show version", "show inventory"


def _first(pattern, text, flags=re.IGNORECASE | re.MULTILINE):
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else None


def _parse_cisco_inventory(text):
    rows = []
    pat = re.compile(
        r'NAME:\s*"([^"]*)"\s*,\s*DESCR:\s*"([^"]*)"\s*\n\s*PID:\s*([^,\n]*?)\s*,\s*VID:\s*([^,\n]*?)\s*,\s*SN:\s*(\S*)',
        re.IGNORECASE)
    for m in pat.finditer(text or ""):
        rows.append({"name": m.group(1), "descr": m.group(2), "pid": m.group(3), "sn": m.group(5)})
    return rows


def _parse_junos_inventory(text):
    rows = []
    for line in (text or "").splitlines():
        if not line.strip() or line.lower().startswith(("hardware inventory", "item ")):
            continue
        cols = re.split(r"\s{2,}", line.strip())
        if len(cols) >= 2:
            rows.append({"name": cols[0], "descr": cols[-1],
                         "pid": cols[2] if len(cols) >= 4 else "",
                         "sn": cols[-2] if len(cols) >= 3 else ""})
    return rows


def _parse(device, version_out, inv_out):
    junos = _is_junos(device)
    info = {"model": None, "serial": None, "os_version": None, "uptime": None,
            "hostname": None, "inventory": []}

    if junos:
        info["model"] = _first(r"^Model:\s*(\S+)", version_out)
        info["hostname"] = _first(r"^Hostname:\s*(\S+)", version_out)
        info["os_version"] = _first(r"Junos:\s*(\S+)", version_out)
        info["inventory"] = _parse_junos_inventory(inv_out)
        chassis = next((r for r in info["inventory"] if r["name"].lower().startswith("chassis")), None)
        if chassis and chassis["sn"]:
            info["serial"] = chassis["sn"]
    else:
        info["os_version"] = (_first(r"(?:system|NXOS):\s+version\s+(\S+)", version_out)
                              or _first(r"Version\s+([\w.()\-]+)", version_out))
        info["uptime"] = _first(r"uptime is\s+(.+)", version_out)
        info["model"] = (_first(r"^cisco\s+(\S+.*?)\s+\(.*?\)\s+processor", version_out)
                         or _first(r"^cisco\s+(\S+(?:\s\S+)?)\s+(?:Chassis|\()", version_out)
                         or _first(r"^\s*(?:cisco|Cisco)\s+(.+?)\s*$", version_out))
        info["inventory"] = _parse_cisco_inventory(inv_out)
        if info["inventory"]:
            first = info["inventory"][0]
            info["serial"] = first["sn"] or None
            if not info["model"] or len(info["model"]) > 60:
                info["model"] = first["pid"] or first["descr"]
    return info


def get_hardware(device, force=False):
    """Return cached hardware info, collecting it over SSH when stale."""
    dev_id = device["id"]
    with _lock:
        hit = _cache.get(dev_id)
    if hit and not force and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    ver_cmd, inv_cmd = _commands(device)
    result = {"collected_at": time.time(), "error": None, "raw_version": "", "raw_inventory": ""}
    try:
        version_out = run_command(device, ver_cmd) or ""
        try:
            inv_out = run_command(device, inv_cmd) or ""
        except Exception as e:                      # inventory is optional
            inv_out = f"{inv_cmd}: {e}"
        result.update(_parse(device, version_out, inv_out))
        result["raw_version"] = version_out
        result["raw_inventory"] = inv_out
    except Exception as e:
        result["error"] = str(e)
        if hit:                                     # keep stale data over nothing
            stale = dict(hit[1]); stale["error"] = str(e); return stale

    with _lock:
        _cache[dev_id] = (time.time(), result)
    return result


def peek(device_id):
    with _lock:
        hit = _cache.get(device_id)
    return hit[1] if hit else None
