"""
Topology discovery via LLDP — the "Topology" + "LLDP relationships" boxes
in the architecture diagram.

Runs `show lldp neighbors detail` (vendor-specific syntax) against every
reachable device on a schedule, parses the local port / remote device /
remote port out of each vendor's output format, and stores the resulting
edges in store.py so:
  - the frontend topology map can draw real links instead of a synthetic
    tiered layout (see routes/topology.py)
  - services/correlation.py can find LLDP-adjacent devices to correlate
    alerts across a link (e.g. Link Down on one side + BGP Session Down
    on the directly-connected neighbor)

This intentionally only needs read-only `show` output over the same SSH
session everything else in this app already uses — no NETCONF/gNMI
dependency for basic adjacency discovery.
"""
import os
import re
import json
import uuid
import threading

import store
from services.ssh import run_command

_LLDP_COMMANDS = {
    "junos": "show lldp neighbors",
    "nxos":  "show lldp neighbors detail",
    "ios":   "show lldp neighbors detail",
    "xr":    "show lldp neighbors detail",
    "eos":   "show lldp neighbors detail",
    "srl":   "show system lldp neighbor",
}


def _os_key(device: dict) -> str:
    dt = (device.get("device_type") or "").lower()
    if "junos" in dt or "juniper" in dt:
        return "junos"
    if "nxos" in dt or "nx-os" in dt:
        return "nxos"
    if "arista" in dt or "eos" in dt:
        return "eos"
    if "nokia" in dt or "srl" in dt:
        return "srl"
    if "xr" in dt:
        return "xr"
    return "ios"


def _parse_ios_nxos_detail(output: str) -> list:
    """Parse Cisco IOS / IOS-XE / NX-OS / IOS-XR 'show lldp neighbors detail'.
    Each neighbor block starts with 'Local Intf:' (IOS), 'Local Interface:'
    (IOS-XR) or 'Local Port id:' (NX-OS)."""
    edges = []
    blocks = re.split(r"\n(?=\s*Local (?:Intf|Interface|Port id):)", output)
    for block in blocks:
        local_m = re.search(r"Local (?:Intf|Interface|Port id):\s*(\S+)", block)
        # ^\s*Port id: -> the REMOTE port line (not the 'Local Port id:' line)
        remote_port_m = re.search(r"(?m)^\s*Port id:\s*(\S+)", block)
        remote_sys_m = re.search(r"(?m)^\s*System Name:\s*(\S+)", block)
        if not local_m or not remote_sys_m:
            continue
        edges.append({
            "a_iface":       local_m.group(1),
            "b_device_name": remote_sys_m.group(1).strip(","),
            "b_iface":       remote_port_m.group(1) if remote_port_m else "",
        })
    return edges


def _parse_junos(output: str) -> list:
    """Parse JunOS 'show lldp neighbors' table:
    Local Interface  Parent Interface  Chassis Id  Port info  System Name"""
    edges = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0] in ("Local", "---"):
            continue
        edges.append({
            "a_iface":       parts[0],
            "b_iface":       parts[3] if len(parts) > 3 else "",
            "b_device_name": parts[-1],
        })
    return edges


def _parse_eos(output: str) -> list:
    """Arista EOS 'show lldp neighbors detail':
    Interface Ethernet1 detected 1 LLDP neighbors:
      Neighbor 001c.7300.0001/Ethernet1, age 12 seconds
      - Port ID     : "Ethernet1"
      - System Name: "pe1" """
    edges = []
    for iface_block in re.split(r"(?m)^Interface\s+", output)[1:]:
        local = iface_block.split()[0].rstrip(",")
        for nb in re.split(r"(?m)^\s*Neighbor\s", iface_block)[1:]:
            sys_m  = re.search(r'System Name:\s*"?([^"\r\n]+)"?', nb)
            port_m = re.search(r'Port ID\s*:\s*"?([^"\r\n]+)"?', nb)
            if not sys_m:
                continue
            edges.append({
                "a_iface":       local,
                "b_iface":       port_m.group(1).strip() if port_m else "",
                "b_device_name": sys_m.group(1).strip(),
            })
    return edges


def _parse_srl(output: str) -> list:
    """Nokia SR Linux 'show system lldp neighbor' (boxed table; columns are
    located by header name so column order/extra columns don't matter)."""
    edges, cols = [], None
    for line in output.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cols is None:
            if "Name" in cells and any("System Name" in c for c in cells):
                cols = {
                    "local":  cells.index("Name"),
                    "system": next(i for i, c in enumerate(cells) if "System Name" in c),
                    "port":   next((i for i, c in enumerate(cells) if c.endswith("Port") or "Port ID" in c), None),
                }
            continue
        if len(cells) <= max(cols["local"], cols["system"]) or not cells[cols["system"]]:
            continue
        edges.append({
            "a_iface":       cells[cols["local"]],
            "b_iface":       cells[cols["port"]] if cols["port"] is not None and cols["port"] < len(cells) else "",
            "b_device_name": cells[cols["system"]],
        })
    return edges


def _parse_lldp(device: dict, output: str) -> list:
    key = _os_key(device)
    if key == "junos":
        return _parse_junos(output)
    if key == "eos":
        return _parse_eos(output)
    if key == "srl":
        return _parse_srl(output)
    return _parse_ios_nxos_detail(output)


# ── Neighbor name -> managed device ────────────────────────────────────────────
# LLDP reports the neighbor's *hostname* ("pe3", "RR2.lab.local"), while
# devices.yaml holds the label you gave it ("PE3-Arista"). Match exactly first,
# then ignoring case / domain suffix, then on a delimiter-bounded prefix.
def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").split(".")[0].lower())


def _find_device(name: str):
    if not name:
        return None
    exact = store.get_device_by_name(name)
    if exact:
        return exact
    target = _norm(name)
    devices = store.get_all_devices()
    for d in devices:
        if _norm(d["name"]) == target:
            return d
    if len(target) >= 2:
        for d in devices:
            label = (d["name"] or "").lower()
            host = name.split(".")[0].lower()
            if label.startswith(host + "-") or label.startswith(host + "_") or \
               host.startswith(label + "-") or host.startswith(label + "_"):
                return d
    return None


# ── Manual links (for devices without LLDP) ────────────────────────────────────
_MANUAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "instance", "manual_links.json")
_manual_lock = threading.Lock()


def _load_manual() -> list:
    try:
        with open(_MANUAL_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save_manual(links: list):
    os.makedirs(os.path.dirname(_MANUAL_PATH), exist_ok=True)
    with open(_MANUAL_PATH, "w") as f:
        json.dump(links, f, indent=2)


def get_manual_links() -> list:
    """Manual links, with names refreshed and links to deleted devices dropped."""
    out = []
    with _manual_lock:
        for l in _load_manual():
            a, b = store.get_device(l["a_device_id"]), store.get_device(l["b_device_id"])
            if a and b:
                out.append({**l, "a_device_name": a["name"], "b_device_name": b["name"],
                            "b_known": True, "source": "manual"})
    return out


def add_manual_link(a_id: str, b_id: str, a_iface: str = "", b_iface: str = "") -> dict:
    if a_id == b_id:
        raise ValueError("Pick two different devices")
    if not store.get_device(a_id) or not store.get_device(b_id):
        raise ValueError("Device not found")
    with _manual_lock:
        links = _load_manual()
        for l in links:                                    # already there (either direction)
            if {l["a_device_id"], l["b_device_id"]} == {a_id, b_id} and \
               {l.get("a_iface", ""), l.get("b_iface", "")} == {a_iface.strip(), b_iface.strip()}:
                raise ValueError("That link already exists")
        link = {"id": str(uuid.uuid4()), "a_device_id": a_id, "a_iface": a_iface.strip(),
                "b_device_id": b_id, "b_iface": b_iface.strip()}
        links.append(link)
        _save_manual(links)
    return link


def delete_manual_link(link_id: str) -> bool:
    with _manual_lock:
        links = _load_manual()
        kept = [l for l in links if l["id"] != link_id]
        if len(kept) == len(links):
            return False
        _save_manual(kept)
        return True


# Per-device result of the last discovery run, so the UI can say *why* a map
# is empty (LLDP off on the device, SSH failure, unparseable output, ...).
_last_report: dict = {}


def get_report() -> dict:
    return dict(_last_report)


def discover_topology(devices: list) -> list:
    """Poll LLDP neighbors on every reachable device and return a fresh
    edge list. Does not mutate the store — caller decides when to swap it
    in (see poller.py's scheduled job)."""
    edges = []
    seen_pairs = set()
    report = {}

    for device in devices:
        name = device["name"]
        if not device.get("ssh_user"):
            report[name] = {"neighbors": 0, "note": "No SSH credentials"}
            continue
        if device.get("status") == "down":
            report[name] = {"neighbors": 0, "note": "Device is down"}
            continue
        try:
            output = run_command(device, _LLDP_COMMANDS[_os_key(device)])
        except Exception as e:
            print(f"[TOPOLOGY] LLDP query failed for {name}: {e}")
            report[name] = {"neighbors": 0, "note": f"SSH/command failed: {str(e).splitlines()[0][:120]}"}
            continue

        neighbors = _parse_lldp(device, output or "")
        if not neighbors:
            low = (output or "").lower()
            if not (output or "").strip() or "not enabled" in low or "invalid" in low or "not running" in low or "no lldp" in low:
                note = "LLDP is not enabled on this device (or the command is not supported)"
            else:
                note = "LLDP is on but reported no neighbors (or the output format wasn't recognised)"
            report[name] = {"neighbors": 0, "note": note}
            continue
        report[name] = {"neighbors": len(neighbors), "note": ""}

        for neighbor in neighbors:
            b_name = neighbor.get("b_device_name", "")
            b_device = _find_device(b_name)
            b_device_id = b_device["id"] if b_device else None

            # Dedup: an edge discovered from both ends is one edge, not two.
            pair_key = tuple(sorted([
                f"{device['id']}:{neighbor['a_iface']}",
                f"{b_device_id or b_name}:{neighbor.get('b_iface', '')}",
            ]))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            edges.append({
                "a_device_id":   device["id"],
                "a_device_name": device["name"],
                "a_iface":       neighbor["a_iface"],
                "b_device_id":   b_device_id,
                "b_device_name": b_device["name"] if b_device else b_name,
                "b_iface":       neighbor.get("b_iface", ""),
                # True only when the neighbor is a device we manage/poll —
                # LLDP happily reports neighbors (phones, APs, unmanaged
                # switches) that aren't in devices.yaml at all.
                "b_known":       b_device_id is not None,
                "source":        "lldp",
            })

    _last_report.clear()
    _last_report.update(report)
    return edges


def run_discovery_cycle():
    """Entry point called by the scheduler (see poller.py)."""
    devices = store.get_all_devices()
    edges = discover_topology(devices)
    store.set_topology_edges(edges)
    print(f"[TOPOLOGY] Discovered {len(edges)} LLDP edge(s) across {len(devices)} device(s).")
    return edges
