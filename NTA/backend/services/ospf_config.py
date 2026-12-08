"""
OSPF configuration service.

Flow (enforced by routes/ospf.py):

    validate  ->  preview (exact commands, nothing sent)
              ->  apply   (needs confirm + the preview's hash, backs up the
                           current OSPF config first, pushes, then verifies
                           neighbors)
              ->  rollback (re-applies the stored inverse commands)

Supported platforms: IOS/IOS-XE, NX-OS, IOS-XR, Arista EOS, Junos, Nokia SR Linux.
Every value that ends up inside a CLI command is validated against a strict
pattern first, so a request can never smuggle extra commands into the session.
"""
import hashlib
import ipaddress
import json
import re
import time

from services.ssh import (
    os_family, run_command, apply_remediation, get_ospf_neighbor_command,
)

# ── Validation ────────────────────────────────────────────────────────────────

_IFACE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9/\-.:_]{0,63}$")
# Interfaces that normally carry the SSH/management session. Touching them can
# cut the agent off from the device, so they need an explicit force flag.
_MGMT_RE = re.compile(r"^(mgmt|management|mgmteth|fxp|em0|me0|ma\d|oob)", re.I)
_NETWORK_TYPES = ("point-to-point", "broadcast")


class OspfConfigError(ValueError):
    pass


def _area(value) -> str:
    """Accept 0, '0', 1 or dotted '0.0.0.0'; return dotted-decimal."""
    s = str(value).strip()
    if re.fullmatch(r"\d{1,10}", s):
        n = int(s)
        if n > 4294967295:
            raise OspfConfigError("area out of range")
        return str(ipaddress.IPv4Address(n))
    try:
        return str(ipaddress.IPv4Address(s))
    except ValueError:
        raise OspfConfigError(f"invalid area '{value}' (use 0, 1 or a.b.c.d)")


def _int(value, name, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise OspfConfigError(f"{name} must be a number")
    if not lo <= n <= hi:
        raise OspfConfigError(f"{name} must be between {lo} and {hi}")
    return n


def validate(cfg: dict, force: bool = False) -> dict:
    """Return a cleaned copy of cfg or raise OspfConfigError."""
    if not isinstance(cfg, dict):
        raise OspfConfigError("config must be an object")

    clean = {
        "process_id": _int(cfg.get("process_id", 1), "process_id", 1, 65535),
        "area": _area(cfg.get("area", 0)),
        "router_id": "",
        "interfaces": [],
        "remove_process": bool(cfg.get("remove_process", False)),
    }

    rid = str(cfg.get("router_id") or "").strip()
    if rid:
        try:
            ip = ipaddress.IPv4Address(rid)
        except ValueError:
            raise OspfConfigError(f"router_id '{rid}' is not a valid IPv4 address")
        if ip.is_unspecified or ip.is_multicast:
            raise OspfConfigError("router_id cannot be 0.0.0.0 or multicast")
        clean["router_id"] = str(ip)

    ifaces = cfg.get("interfaces") or []
    if not isinstance(ifaces, list):
        raise OspfConfigError("interfaces must be a list")
    if not ifaces and not clean["remove_process"]:
        raise OspfConfigError("add at least one interface")
    if len(ifaces) > 64:
        raise OspfConfigError("too many interfaces (max 64)")

    seen = set()
    for item in ifaces:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise OspfConfigError("each interface must be a name or an object")
        name = str(item.get("name", "")).strip()
        if not _IFACE_RE.match(name):
            raise OspfConfigError(f"invalid interface name '{name}'")
        if name.lower() in seen:
            raise OspfConfigError(f"interface '{name}' listed twice")
        seen.add(name.lower())
        if _MGMT_RE.match(name) and not force:
            raise OspfConfigError(
                f"'{name}' looks like a management interface; enabling OSPF there "
                f"could cut off the agent's SSH session. Tick 'force' if you are sure."
            )
        entry = {"name": name, "passive": bool(item.get("passive", False))}
        if item.get("cost") not in (None, ""):
            entry["cost"] = _int(item["cost"], f"cost on {name}", 1, 65535)
        nt = item.get("network_type")
        if nt:
            if nt not in _NETWORK_TYPES:
                raise OspfConfigError(f"network_type must be one of {_NETWORK_TYPES}")
            entry["network_type"] = nt
        clean["interfaces"].append(entry)

    return clean


# ── Per-platform command builders ─────────────────────────────────────────────

def _undotted(area: str) -> str:
    """0.0.0.0 -> 0 for platforms that read plain numbers more naturally."""
    n = int(ipaddress.IPv4Address(area))
    return str(n)


def _build_ios(c, remove):
    pid = c["process_id"]
    if remove and c["remove_process"]:
        return [f"no router ospf {pid}"]
    cmds = []
    if not remove:
        cmds.append(f"router ospf {pid}")
        if c["router_id"]:
            cmds.append(f"router-id {c['router_id']}")
        cmds += [f"passive-interface {i['name']}" for i in c["interfaces"] if i["passive"]]
        cmds.append("exit")
    else:
        cmds.append(f"router ospf {pid}")
        cmds += [f"no passive-interface {i['name']}" for i in c["interfaces"] if i["passive"]]
        cmds.append("exit")
    for i in c["interfaces"]:
        cmds.append(f"interface {i['name']}")
        if remove:
            cmds.append(f"no ip ospf {pid} area {c['area']}")
            if "cost" in i:
                cmds.append("no ip ospf cost")
            if "network_type" in i:
                cmds.append("no ip ospf network")
        else:
            cmds.append(f"ip ospf {pid} area {c['area']}")
            if "cost" in i:
                cmds.append(f"ip ospf cost {i['cost']}")
            if "network_type" in i:
                cmds.append(f"ip ospf network {i['network_type']}")
        cmds.append("exit")
    return cmds


def _build_nxos(c, remove):
    pid = c["process_id"]
    if remove and c["remove_process"]:
        return [f"no router ospf {pid}"]
    cmds = [] if remove else ["feature ospf"]
    cmds.append(f"router ospf {pid}")
    if c["router_id"] and not remove:
        cmds.append(f"router-id {c['router_id']}")
    cmds.append("exit")
    for i in c["interfaces"]:
        cmds.append(f"interface {i['name']}")
        if remove:
            cmds.append(f"no ip router ospf {pid} area {c['area']}")
        else:
            cmds.append(f"ip router ospf {pid} area {c['area']}")
            if "cost" in i:
                cmds.append(f"ip ospf cost {i['cost']}")
            if "network_type" in i:
                cmds.append(f"ip ospf network {i['network_type']}")
            if i["passive"]:
                cmds.append("ip ospf passive-interface")
        cmds.append("exit")
    return cmds


def _build_xr(c, remove):
    pid = c["process_id"]
    if remove and c["remove_process"]:
        return [f"no router ospf {pid}", "commit"]
    cmds = [f"router ospf {pid}"]
    if c["router_id"] and not remove:
        cmds.append(f"router-id {c['router_id']}")
    cmds.append(f"area {_undotted(c['area'])}")
    for i in c["interfaces"]:
        if remove:
            cmds.append(f"no interface {i['name']}")
            continue
        cmds.append(f"interface {i['name']}")
        if "cost" in i:
            cmds.append(f"cost {i['cost']}")
        if "network_type" in i:
            cmds.append(f"network {i['network_type']}")
        if i["passive"]:
            cmds.append("passive enable")
        cmds.append("exit")
    cmds += ["exit", "exit", "commit"]
    return cmds


def _build_eos(c, remove):
    pid = c["process_id"]
    if remove and c["remove_process"]:
        return [f"no router ospf {pid}"]
    cmds = [f"router ospf {pid}"]
    if c["router_id"] and not remove:
        cmds.append(f"router-id {c['router_id']}")
    for i in c["interfaces"]:
        if i["passive"]:
            cmds.append(("no " if remove else "") + f"passive-interface {i['name']}")
    cmds.append("exit")
    for i in c["interfaces"]:
        cmds.append(f"interface {i['name']}")
        if remove:
            cmds.append("no ip ospf area")
            if "cost" in i:
                cmds.append("no ip ospf cost")
            if "network_type" in i:
                cmds.append("no ip ospf network")
        else:
            cmds.append(f"ip ospf area {c['area']}")
            if "cost" in i:
                cmds.append(f"ip ospf cost {i['cost']}")
            if "network_type" in i:
                cmds.append(f"ip ospf network {i['network_type']}")
        cmds.append("exit")
    return cmds


def _build_junos(c, remove):
    verb = "delete" if remove else "set"
    if remove and c["remove_process"]:
        return ["delete protocols ospf"]
    cmds = []
    if c["router_id"] and not remove:
        cmds.append(f"set routing-options router-id {c['router_id']}")
    for i in c["interfaces"]:
        base = f"{verb} protocols ospf area {c['area']} interface {i['name']}"
        if remove:
            cmds.append(base)
            continue
        cmds.append(base)
        if "cost" in i:
            cmds.append(f"{base} metric {i['cost']}")
        if "network_type" in i:
            jt = "p2p" if i["network_type"] == "point-to-point" else "nbma"
            if i["network_type"] == "broadcast":
                jt = None
            if jt:
                cmds.append(f"{base} interface-type {jt}")
        if i["passive"]:
            cmds.append(f"{base} passive")
    return cmds


def _build_srl(c, remove):
    inst = f"network-instance default protocols ospf instance {c['process_id']}"
    if remove and c["remove_process"]:
        return [f"delete / {inst}"]
    cmds = []
    if remove:
        for i in c["interfaces"]:
            cmds.append(f"delete / {inst} area {c['area']} interface {i['name']}")
        return cmds
    cmds += [f"set / {inst} admin-state enable", f"set / {inst} version ospf-v2"]
    if c["router_id"]:
        cmds.append(f"set / {inst} router-id {c['router_id']}")
    for i in c["interfaces"]:
        base = f"set / {inst} area {c['area']} interface {i['name']}"
        cmds.append(f"{base} admin-state enable")
        if "cost" in i:
            cmds.append(f"{base} metric {i['cost']}")
        if "network_type" in i:
            cmds.append(f"{base} interface-type {i['network_type']}")
        if i["passive"]:
            cmds.append(f"{base} passive true")
    return cmds


_BUILDERS = {
    "ios": _build_ios, "nxos": _build_nxos, "xr": _build_xr,
    "eos": _build_eos, "junos": _build_junos, "srl": _build_srl,
}

_BACKUP_CMD = {
    "ios":   "show running-config | section ospf",
    "nxos":  "show running-config ospf",
    "xr":    "show running-config router ospf",
    "eos":   "show running-config section ospf",
    "junos": "show configuration protocols ospf",
    "srl":   "info from running network-instance default protocols ospf",
}


def build_commands(device: dict, clean_cfg: dict, remove: bool = False) -> list:
    return _BUILDERS[os_family(device)](clean_cfg, remove)


def fingerprint(device_id: str, commands: list) -> str:
    """Hash tying an apply request to exactly what was previewed."""
    raw = json.dumps([device_id, commands], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def preview(device: dict, cfg: dict, force: bool = False) -> dict:
    clean = validate(cfg, force)
    fam = os_family(device)
    commands = build_commands(device, clean)
    return {
        "device": device["name"],
        "platform": fam,
        "config": clean,
        "commands": commands,
        "rollback_commands": build_commands(device, clean, remove=True),
        "hash": fingerprint(device["id"], commands),
        "backup_command": _BACKUP_CMD[fam],
        "verify_command": get_ospf_neighbor_command(device),
    }


# ── Neighbor parsing (all platforms) ──────────────────────────────────────────

_STATE_RE = re.compile(
    r"^(full|2-?way|init|down|loading|exstart|exchange|attempt)(/\S*)?,?$", re.I)
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_TIME_RE = re.compile(r"^\d+:\d{2}(:\d{2})?$|^\d+(\.\d+)?[smhd]?$")


def parse_ospf_neighbors(output: str) -> list:
    """Return [{'neighbor_id', 'state', 'interface'}] from any supported
    platform's 'show ospf neighbor' output (IOS/XR/NX-OS/EOS/Junos/SRL)."""
    rows = []
    for raw in (output or "").splitlines():
        line = re.sub(r"[|│┃]", " ", raw)
        parts = line.split()
        if len(parts) < 3:
            continue
        state_idx = next((k for k, t in enumerate(parts) if _STATE_RE.match(t)), None)
        ip_idx = next((k for k, t in enumerate(parts) if _IPV4_RE.match(t)), None)
        if state_idx is None or ip_idx is None:
            continue
        state = parts[state_idx].rstrip(",")
        iface = ""
        for t in reversed(parts):
            if (not _IPV4_RE.match(t) and not _STATE_RE.match(t.rstrip(","))
                    and not _TIME_RE.match(t) and re.search(r"[A-Za-z]", t)
                    and re.search(r"\d", t)):
                iface = t
                break
        rows.append({"neighbor_id": parts[ip_idx], "state": state, "interface": iface})
    return rows


def neighbors_not_full(output: str) -> list:
    return [n for n in parse_ospf_neighbors(output)
            if not n["state"].lower().startswith("full")]


# ── Apply / verify / rollback ─────────────────────────────────────────────────

def apply(device: dict, cfg: dict, expected_hash: str, force: bool = False,
          verify_wait: int = 10, user: str = "") -> dict:
    """Push the previewed config. Raises OspfConfigError if the hash does not
    match what a fresh preview produces (config changed since preview)."""
    pv = preview(device, cfg, force)
    if pv["hash"] != expected_hash:
        raise OspfConfigError("the commands changed since the preview — preview again before applying")

    try:
        backup = run_command(device, pv["backup_command"])
    except Exception as e:
        raise OspfConfigError(f"could not back up the current OSPF config, nothing was changed: {e}")

    output = apply_remediation(device, pv["commands"])

    time.sleep(max(0, verify_wait))
    verify_out, verify_err = "", ""
    try:
        verify_out = run_command(device, pv["verify_command"])
    except Exception as e:
        verify_err = str(e)

    neighbors = parse_ospf_neighbors(verify_out)
    problems = neighbors_not_full(verify_out)
    cli_errors = [l for l in (output or "").splitlines()
                  if re.search(r"invalid input|% ?error|syntax error|unknown command|incomplete command|error:", l, re.I)]

    process_existed = bool(re.search(
        rf"router ospf {pv['config']['process_id']}\b|instance {pv['config']['process_id']}\b|protocols\s*\{{?\s*ospf",
        backup or "", re.I))
    # only delete the whole process on rollback if we created it
    rb_cfg = dict(pv["config"], remove_process=not process_existed)
    rollback = build_commands(device, rb_cfg, remove=True)

    status = "failed" if cli_errors else ("warning" if problems or verify_err else "ok")
    audit = {
        "kind": "ospf_config",
        "device_id": device["id"], "device": device["name"], "user": user,
        "status": status, "commands": pv["commands"],
        "rollback_commands": rollback, "backup": backup,
    }
    return {
        "status": status, "output": output, "cli_errors": cli_errors,
        "backup": backup, "neighbors": neighbors,
        "neighbors_not_full": problems, "verify_error": verify_err,
        "rollback_commands": rollback, "audit": audit,
        "verify_command": pv["verify_command"],
    }


def rollback(device: dict, rollback_commands: list) -> dict:
    if not rollback_commands:
        raise OspfConfigError("nothing to roll back")
    output = apply_remediation(device, rollback_commands)
    return {"output": output}
