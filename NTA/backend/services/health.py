"""
Health Checker — services/health.py

Runs alongside the existing poller/drift jobs to catch everything that
reachability + interface-up/down + config-drift checks miss:

  - CPU utilization       (default alert threshold: 85%)
  - Memory utilization    (default alert threshold: 90%)
  - Interface bandwidth   (default alert threshold: 90% of interface speed)
  - Interface errors      (any increase in CRC/input/output error counters)
  - BGP session down      (peer not in Established state)
  - OSPF neighbor flap    (neighbor not in Full state)
  - Latency / packet loss (default: >150ms avg RTT or >5% loss over 5 pings)
  - Environmental alarms  (temperature/fan/power keywords in show environment)

All thresholds are hardcoded defaults below, overridable via environment
variables so they don't require code changes to tune.

Design mirrors services/drift.py: a single run_health_cycle() is scheduled
on the shared APScheduler, one pass per device per interval. Alerts are
raised/auto-resolved the same way the poller does interface Link Down
alerts (store.alert_exists / store.add_alert / store.resolve_alert),
so they show up in the normal alerts -> tickets pipeline automatically.
"""
import os
import re
import subprocess
import platform
import threading
from datetime import datetime

import store
from services import correlation, alert_policy
from services.ssh import run_command
from services.diagnostics import _find_down_bgp_peer, _find_flapped_ospf_neighbor, _find_error_interface
from services import rules as rule_engine
from services import pipeline
from services import protocols

from services import intervals as _iv
HEALTH_INTERVAL = _iv.get("HEALTH_INTERVAL", "60")   # seconds between checks (CHECK_INTERVAL overrides)
# Routing checks (BGP / OSPF / LLDP) run on their own, faster loop and raise a
# ticket on the FIRST bad reading (no 3-check debounce).
ROUTING_INTERVAL = _iv.get("ROUTING_INTERVAL", "10")
IMMEDIATE_ALERT_TYPES = {t.strip() for t in os.getenv(
    "IMMEDIATE_ALERT_TYPES",
    "BGP Session Down,OSPF Neighbor Flap,LLDP Neighbor Lost," + ",".join(protocols.NEW_ALERT_TYPES)
).split(",") if t.strip()}

# Thresholds now live in the Rule Engine (services/rules.py) — see
# rule_engine.evaluate()/threshold() calls below. Kept out of this file so
# there's a single place (and, via routes/rules.py, a single API) to view
# or change them, instead of thresholds scattered across every collector.
PING_PROBE_COUNT        = int(os.getenv("HEALTH_PING_COUNT", "5"))

_broadcast_fn = None
_lock = threading.Lock()


# ── OSPF neighbor parsing (vendor-neutral) ───────────────────────────────────
_OSPF_STATE_RE = re.compile(r"\b(full|2-?way|init|exstart|exchange|loading|attempt|down)\b", re.I)
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def _parse_ospf_neighbors(output: str) -> dict:
    """Return {neighbor_id: state} from any vendor's 'show ospf neighbor' output."""
    result = {}
    for line in (output or "").splitlines():
        ip = _IPV4_RE.search(line)
        st = _OSPF_STATE_RE.search(line)
        if ip and st:
            result[ip.group(0)] = st.group(1).lower()
    return result


def _ospf_ifaces(output: str) -> dict:
    """{neighbor_id: interface} — last column, or column 2 on JunOS (last col is Dead time)."""
    res = {}
    for line in (output or "").splitlines():
        parts = line.split()
        ip = _IPV4_RE.search(line)
        if ip and _OSPF_STATE_RE.search(line) and len(parts) >= 4:
            res[ip.group(0)] = parts[1] if parts[-1].isdigit() else parts[-1]
    return res


def _ospf_problem(device_id, output: str):
    """(description, interface) of an OSPF problem, or None. Flags neighbors not
    in Full AND neighbors that were Full earlier (even before a backend restart —
    the memory is saved to disk) but have vanished (adjacency fully cut)."""
    current = _parse_ospf_neighbors(output)
    ifaces = _ospf_ifaces(output)
    seen = protocols.seen_keys(device_id, "ospf")
    bad = [f"{n} ({st})" for n, st in current.items() if st != "full"]
    if bad:
        first = next(n for n, st in current.items() if st != "full")
        return f"{', '.join(bad)} is not in Full state", ifaces.get(first, "")
    protocols.mark_seen(device_id, "ospf", [n for n, st in current.items() if st == "full"], ifaces)
    missing = sorted(seen - set(current))
    if missing:
        return (f"{', '.join(missing)} is no longer present (adjacency lost)",
                protocols.last_iface(device_id, "ospf", missing[0]))
    return None


def set_broadcast(fn):
    global _broadcast_fn
    _broadcast_fn = fn


def _emit(event_type: str, data: dict):
    # A policy-suppressed alert has no id and was never stored: don't show it live.
    if event_type == "alert:new" and (not data or data.get("suppressed")):
        return
    if _broadcast_fn:
        _broadcast_fn(event_type, data)


# ── Alert helpers (raise-if-new / auto-resolve-if-clear) ────────────────────────

def _refresh_open_alert(device: dict, alert_type: str, description: str, interface: str = ""):
    """The condition is still there but may have changed (another neighbor went
    bad). Keep the open alert's text current instead of showing a stale reason."""
    for a in store.get_all_alerts():
        if a["device_id"] == device["id"] and a["type"] == alert_type and a["status"] != "resolved":
            if description and a.get("description") != description:
                a["description"] = description
            if interface and not a.get("interface"):
                a["interface"] = interface
            break


def _raise_alert(device: dict, alert_type: str, severity: str, description: str, interface: str = ""):
    if alert_policy.is_suppressed(device, alert_type):
        return None
    if store.alert_exists(device["id"], alert_type):
        store.reset_counter(device["id"], f"_ok:{alert_type}")
        _refresh_open_alert(device, alert_type, description, interface)
        return None
    # Debounce: fault must persist across several consecutive checks
    # (routing alert types skip this and fire on the first bad reading)
    if alert_type not in IMMEDIATE_ALERT_TYPES:
        if store.bump_counter(device["id"], f"_bad:{alert_type}") < store.ALERT_RAISE_AFTER:
            return None
    store.reset_counter(device["id"], f"_bad:{alert_type}")
    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    severity,
        "type":        alert_type,
        "interface":   interface,
        "description": description,
        "status":      "new",
    })
    print(f"[HEALTH] 🚨 Alert: [{severity}] {device['name']} — {alert_type}")
    _emit("alert:new", alert)
    return alert


def _clear_alert(device: dict, alert_type: str):
    store.reset_counter(device["id"], f"_bad:{alert_type}")
    for alert in store.get_all_alerts():
        if (alert["device_id"] == device["id"]
                and alert["type"] == alert_type
                and alert["status"] != "resolved"):
            if store.bump_counter(device["id"], f"_ok:{alert_type}") < store.ALERT_CLEAR_AFTER:
                continue
            store.reset_counter(device["id"], f"_ok:{alert_type}")
            store.resolve_alert(alert["id"])
            _emit("alert:resolved", {"id": alert["id"]})
            print(f"[HEALTH] ✅ Cleared: {device['name']} — {alert_type}")


# ── CPU ──────────────────────────────────────────────────────────────────────────

def _cpu_command(device: dict) -> str:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return "show chassis routing-engine"
    return "show processes cpu"


def _parse_cpu_pct(output: str, device: dict) -> float | None:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        m = re.search(r"Idle\s*:?\s*(\d+(?:\.\d+)?)\s*percent", output, re.IGNORECASE)
        if m:
            return round(100 - float(m.group(1)), 1)
        return None
    if "nxos" in dt:
        m = re.search(r"CPU\s+states\s*:\s*([\d.]+)%\s*user,\s*([\d.]+)%\s*kernel", output, re.IGNORECASE)
        if m:
            return round(float(m.group(1)) + float(m.group(2)), 1)
    # IOS / IOS-XE / IOS-XR common format:
    # "CPU utilization for five seconds: 10%/2%; one minute: 8%; five minutes: 7%"
    m = re.search(r"five minutes:\s*(\d+)%", output, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


# ── Memory ───────────────────────────────────────────────────────────────────────

def _memory_command(device: dict) -> str:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return "show chassis routing-engine"
    if "nxos" in dt:
        return "show system resources"
    return "show processes memory"


def _parse_memory_pct(output: str, device: dict) -> float | None:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        m = re.search(r"Memory utilization\s*:?\s*(\d+(?:\.\d+)?)\s*percent", output, re.IGNORECASE)
        if m:
            return float(m.group(1))
        return None
    if "nxos" in dt:
        m = re.search(r"Memory usage:\s*(\d+)K\s*total,\s*(\d+)K\s*used", output, re.IGNORECASE)
        if m:
            total, used = float(m.group(1)), float(m.group(2))
            return round(used / total * 100, 1) if total else None
        return None
    # IOS: "Processor Pool Total:  123456 Used:  45678 Free:  77778"
    m = re.search(r"Total:\s*(\d+)\s+Used:\s*(\d+)\s+Free:\s*(\d+)", output, re.IGNORECASE)
    if m:
        total, used = float(m.group(1)), float(m.group(2))
        return round(used / total * 100, 1) if total else None
    return None


# ── Bandwidth ────────────────────────────────────────────────────────────────────

def _bandwidth_command(device: dict) -> str | None:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return None   # not implemented for JunOS in this pass
    return "show interfaces"


_IFACE_HEADER_RE = re.compile(r"^(\S+) is (up|down|administratively down)", re.IGNORECASE)
_BW_RE           = re.compile(r"BW\s+(\d+)\s*Kbit", re.IGNORECASE)
_IN_RATE_RE      = re.compile(r"5 minute input rate\s+(\d+)\s*bits/sec", re.IGNORECASE)
_OUT_RATE_RE     = re.compile(r"5 minute output rate\s+(\d+)\s*bits/sec", re.IGNORECASE)


def _parse_bandwidth_utilization(output: str) -> dict:
    """Returns {iface_name: utilization_pct} for every interface with a
    parseable bandwidth + 5-minute rate figure (IOS/IOS-XE/NX-OS style)."""
    results = {}
    iface = None
    bw_kbit = in_rate = out_rate = None

    def _flush():
        if iface and bw_kbit:
            util = max(in_rate or 0, out_rate or 0) / (bw_kbit * 1000) * 100
            results[iface] = round(util, 1)

    for line in output.splitlines():
        m = _IFACE_HEADER_RE.match(line.strip())
        if m:
            _flush()
            iface, bw_kbit, in_rate, out_rate = m.group(1), None, None, None
            continue
        bw_m = _BW_RE.search(line)
        if bw_m:
            bw_kbit = int(bw_m.group(1))
        in_m = _IN_RATE_RE.search(line)
        if in_m:
            in_rate = int(in_m.group(1))
        out_m = _OUT_RATE_RE.search(line)
        if out_m:
            out_rate = int(out_m.group(1))
    _flush()
    return results


# ── Environmental ────────────────────────────────────────────────────────────────

_ENV_COMMANDS = {
    "ios":   "show environment all",
    "xr":    "show environment",
    "nxos":  "show environment",
    "junos": "show chassis environment",
}

_ENV_ALARM_RE = re.compile(
    r"(critical|fault|failed|failure|shutdown|over.?temp|alarm)\b", re.IGNORECASE
)
_ENV_OK_CONTEXT_RE = re.compile(r"\b(ok|normal|good|present)\b", re.IGNORECASE)


def _env_command(device: dict) -> str:
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return _ENV_COMMANDS["junos"]
    if "nxos" in dt:
        return _ENV_COMMANDS["nxos"]
    if "xr" in dt:
        return _ENV_COMMANDS["xr"]
    return _ENV_COMMANDS["ios"]


def _find_environmental_alarm(output: str) -> str | None:
    """Best-effort scan for temperature/fan/power alarm keywords. Vendor
    'show environment' formats vary widely, so this looks for common
    fault vocabulary rather than parsing a specific table layout."""
    for line in output.splitlines():
        if _ENV_ALARM_RE.search(line) and not _ENV_OK_CONTEXT_RE.search(line):
            return line.strip()
    return None


# ── Latency / packet loss (ICMP, no SSH needed) ─────────────────────────────────

def _ping_stats(ip: str, count: int = PING_PROBE_COUNT) -> dict:
    """Send `count` ICMP probes and return {loss_pct, avg_latency_ms} or
    {loss_pct: 100, avg_latency_ms: None} if the host doesn't respond."""
    is_windows = platform.system().lower() == "windows"
    count_flag = "-n" if is_windows else "-c"
    cmd = ["ping", count_flag, str(count), ip]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=count * 2 + 5, text=True)
        out = proc.stdout
    except Exception:
        return {"loss_pct": 100.0, "avg_latency_ms": None}

    loss_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:packet )?loss", out, re.IGNORECASE)
    loss_pct = float(loss_m.group(1)) if loss_m else 100.0

    avg_m = re.search(r"=\s*[\d.]+/([\d.]+)/[\d.]+", out)   # min/avg/max/mdev
    avg_latency = float(avg_m.group(1)) if avg_m else None

    return {"loss_pct": loss_pct, "avg_latency_ms": avg_latency}


# ── Per-device check orchestration ──────────────────────────────────────────────

def check_device(device: dict):
    """Run every health check for one device. Safe to call even if the
    device is currently unreachable/SSH-down — each check independently
    no-ops on failure so one bad check can't block the others."""
    if device.get("status") not in ("up", "degraded"):
        # Skip devices already known to be fully down — poller.py's
        # Device Unreachable alert already covers that, and CLI checks
        # would just time out.
        return

    # ── Latency / packet loss — ICMP only, doesn't need SSH ────────────────
    try:
        stats = _ping_stats(device["ip"])
        pipeline.write_metric(device, "loss_pct", stats["loss_pct"])
        if stats["avg_latency_ms"]:
            pipeline.write_metric(device, "avg_latency_ms", stats["avg_latency_ms"])
        if rule_engine.evaluate("packet_loss", stats["loss_pct"]):
            _raise_alert(
                device, "Packet Loss", "P2",
                f"{stats['loss_pct']:.0f}% packet loss to {device['name']} "
                f"({device['ip']}) over {PING_PROBE_COUNT} probes "
                f"(threshold {rule_engine.threshold('packet_loss'):.0f}%)."
            )
        else:
            _clear_alert(device, "Packet Loss")

        if stats["avg_latency_ms"] and rule_engine.evaluate("latency", stats["avg_latency_ms"]):
            _raise_alert(
                device, "High Latency", "P3",
                f"Average round-trip latency to {device['name']} is "
                f"{stats['avg_latency_ms']:.0f}ms "
                f"(threshold {rule_engine.threshold('latency'):.0f}ms)."
            )
        else:
            _clear_alert(device, "High Latency")
    except Exception as e:
        print(f"[HEALTH] Ping stats failed for {device['name']}: {e}")

    if device.get("status") != "up":
        return   # SSH not usable — skip CLI-based checks below

    # ── CPU ──────────────────────────────────────────────────────────────────
    try:
        output = run_command(device, _cpu_command(device))
        cpu_pct = _parse_cpu_pct(output, device)
        if cpu_pct is not None:
            pipeline.write_metric(device, "cpu_pct", cpu_pct)
            if rule_engine.evaluate("cpu_utilization", cpu_pct):
                _raise_alert(
                    device, "High CPU Utilization", "P2",
                    f"CPU utilization on {device['name']} is {cpu_pct:.0f}% "
                    f"(threshold {rule_engine.threshold('cpu_utilization'):.0f}%)."
                )
            else:
                _clear_alert(device, "High CPU Utilization")
    except Exception as e:
        print(f"[HEALTH] CPU check failed for {device['name']}: {e}")

    # ── Memory ───────────────────────────────────────────────────────────────
    try:
        output = run_command(device, _memory_command(device))
        mem_pct = _parse_memory_pct(output, device)
        if mem_pct is not None:
            pipeline.write_metric(device, "mem_pct", mem_pct)
            if rule_engine.evaluate("memory_utilization", mem_pct):
                _raise_alert(
                    device, "High Memory Utilization", "P2",
                    f"Memory utilization on {device['name']} is {mem_pct:.0f}% "
                    f"(threshold {rule_engine.threshold('memory_utilization'):.0f}%)."
                )
            else:
                _clear_alert(device, "High Memory Utilization")
    except Exception as e:
        print(f"[HEALTH] Memory check failed for {device['name']}: {e}")

    # ── Bandwidth utilization ──────────────────────────────────────────────────
    try:
        bw_cmd = _bandwidth_command(device)
        if bw_cmd:
            output = run_command(device, bw_cmd)
            utils = _parse_bandwidth_utilization(output)
            hot_ifaces = {i: u for i, u in utils.items() if rule_engine.evaluate("bandwidth_utilization", u)}
            if hot_ifaces:
                worst_iface, worst_pct = max(hot_ifaces.items(), key=lambda kv: kv[1])
                _raise_alert(
                    device, "High Bandwidth Utilization", "P2",
                    f"Interface {worst_iface} on {device['name']} is at "
                    f"{worst_pct:.0f}% of link bandwidth (threshold "
                    f"{rule_engine.threshold('bandwidth_utilization'):.0f}%)."
                )
            else:
                _clear_alert(device, "High Bandwidth Utilization")
    except Exception as e:
        print(f"[HEALTH] Bandwidth check failed for {device['name']}: {e}")

    # ── Interface errors (delta-based: only alert on a fresh increase) ─────────
    try:
        err_cmd = "show interfaces counters errors" if "nxos" in device.get("device_type", "") \
            else "show interfaces counters errors" if device.get("device_type") == "cisco_ios" \
            else "show interfaces | include line|error|CRC|reset"
        output = run_command(device, err_cmd)
        cli_results = [{"command": err_cmd, "output": output}]
        error_iface = _find_error_interface(cli_results)
        prev = store.get_health_state(device["id"], "error_iface")
        if error_iface:
            if error_iface != prev:
                _raise_alert(
                    device, "Interface Errors", "P2",
                    f"Nonzero CRC/input/output errors detected on interface "
                    f"{error_iface} on {device['name']}."
                )
            store.set_health_state(device["id"], "error_iface", error_iface)
        else:
            if prev:
                _clear_alert(device, "Interface Errors")
            store.set_health_state(device["id"], "error_iface", None)
    except Exception as e:
        print(f"[HEALTH] Interface error check failed for {device['name']}: {e}")

    # ── Environmental (temperature/fan/power) ───────────────────────────────────
    try:
        output = run_command(device, _env_command(device))
        alarm_line = _find_environmental_alarm(output)
        if alarm_line:
            _raise_alert(
                device, "Environmental Alarm", "P1",
                f"Environmental alarm on {device['name']}: {alarm_line}"
            )
        else:
            _clear_alert(device, "Environmental Alarm")
    except Exception as e:
        print(f"[HEALTH] Environmental check failed for {device['name']}: {e}")

    # ── gNMI telemetry supplement (opt-in, device["gnmi_enabled"]) ──────────────
    # Fills the diagram's "Telemetry / gNMI" box. Purely additive right now:
    # logs a P3 note if the gNMI session itself fails (useful for catching
    # cert/config drift on devices that are supposed to have it configured),
    # but doesn't yet re-derive CPU/memory/interface alerts from the gNMI
    # payload the way the SSH-based checks above do — the OpenConfig JSON
    # shape varies enough by platform that parsing it into the same
    # rule-engine checks is worth doing as a follow-up once validated
    # against real target devices, rather than guessing the schema here.
    if device.get("gnmi_enabled"):
        try:
            from services import gnmi_telemetry
            if gnmi_telemetry.is_available():
                result = gnmi_telemetry.get_telemetry(device)
                if not result["ok"]:
                    _raise_alert(
                        device, "gNMI Telemetry Unavailable", "P3",
                        f"gNMI is enabled for {device['name']} but the session "
                        f"failed: {result['error']}"
                    )
                else:
                    _clear_alert(device, "gNMI Telemetry Unavailable")
        except Exception as e:
            print(f"[HEALTH] gNMI check failed for {device['name']}: {e}")


# ── LLDP neighbor tracking ───────────────────────────────────────────────────
def _lldp_problem(device: dict, output: str):
    from services import topology
    edges = topology._parse_lldp(device, output)
    current = {f"{e['a_iface']}|{e['b_device_name']}" for e in edges}
    seen = protocols.seen_keys(device["id"], "lldp")
    protocols.mark_seen(device["id"], "lldp", current)
    missing = sorted(seen - current)
    if missing:
        pretty = [m.split("|", 1) for m in missing]
        return ", ".join(f"{r} on {i}" for i, r in pretty) + " no longer seen via LLDP"
    return None


def _pick(cmds: list, *words: str):
    """First command containing every word (get_diag_commands() lists
    'terminal length 0' first on most platforms — never use index 0)."""
    return next((c for c in cmds if all(w in c.lower() for w in words)), None)


def check_routing(device: dict):
    """BGP + OSPF + LLDP + IS-IS + LDP + BFD + route table.

    Raises on the first bad reading. Never skips silently: if the device can't
    be read N times in a row a 'Monitoring Check Failed' alert is raised."""
    from services.ssh import get_diag_commands
    from services import topology

    if device.get("status") != "up":
        # Fully down / SSH-unreachable devices already have a Device Unreachable /
        # SSH Unreachable ticket from the poller; CLI checks would only time out.
        return

    ctx = protocols.Cycle(device, _raise_alert, _clear_alert, run_command)

    # BGP (down / not Established)
    try:
        cmd = _pick(get_diag_commands(device, "BGP Session Down"), "bgp", "summary")
        if cmd:
            output = ctx.run(cmd, "bgp")
            if output is not None:
                down_peers = protocols.bgp_down_peers(output, protocols.os_key(device))
                if down_peers:
                    who = ", ".join(down_peers)
                    _raise_alert(device, "BGP Session Down", "P1",
                                 f"BGP neighbor{'s' if len(down_peers) > 1 else ''} {who} on {device['name']} "
                                 f"{'are' if len(down_peers) > 1 else 'is'} not in Established state.")
                else:
                    _clear_alert(device, "BGP Session Down")
                ctx.feed_bgp(output)          # short-flap detection + expected neighbors
    except Exception as e:
        print(f"[HEALTH] BGP check failed for {device['name']}: {e}")

    # OSPF (not Full / vanished)
    try:
        cmd = _pick(get_diag_commands(device, "OSPF Neighbor Flap"), "ospf", "neighbor")
        if cmd:
            output = ctx.run(cmd, "ospf")
            if output is not None:
                problem = _ospf_problem(device["id"], output)
                if problem:
                    text, iface = problem
                    _raise_alert(device, "OSPF Neighbor Flap", "P2",
                                 f"OSPF neighbor {text} on {device['name']}.", interface=iface)
                else:
                    _clear_alert(device, "OSPF Neighbor Flap")
                ctx.feed_ospf_keys(_parse_ospf_neighbors(output))
    except Exception as e:
        print(f"[HEALTH] OSPF check failed for {device['name']}: {e}")

    # LLDP
    try:
        cmd = topology._LLDP_COMMANDS.get(topology._os_key(device))
        if cmd:
            output = ctx.run(cmd, "lldp")
            if output is not None:
                problem = _lldp_problem(device, output)
                if problem:
                    _raise_alert(device, "LLDP Neighbor Lost", "P3", f"{problem} ({device['name']}).")
                else:
                    _clear_alert(device, "LLDP Neighbor Lost")
    except Exception as e:
        print(f"[HEALTH] LLDP check failed for {device['name']}: {e}")

    # IS-IS, LDP, BFD, OSPF flaps/missing adjacency, route table, expected neighbors
    ctx.run_all()
    ctx.finish()


_routing_lock = threading.Lock()
ROUTING_WORKERS = int(os.getenv("ROUTING_WORKERS", "8"))


def run_routing_cycle():
    """Fast loop entry point (ROUTING_INTERVAL): routing checks only.
    Devices are checked in parallel, so one slow or hung device can no longer
    delay the 10-second check on every other device."""
    from concurrent.futures import ThreadPoolExecutor
    with _routing_lock:
        devices = store.get_all_devices()

        def _one(device):
            try:
                check_routing(device)
            except Exception as e:
                print(f"[HEALTH] Routing check error on {device.get('name')}: {e}")

        if not devices:
            return
        with ThreadPoolExecutor(max_workers=max(1, min(ROUTING_WORKERS, len(devices)))) as pool:
            list(pool.map(_one, devices))


def run_health_cycle():
    """Scheduled entry point — one pass over all devices."""
    with _lock:
        for device in store.get_all_devices():
            try:
                check_device(device)
            except Exception as e:
                print(f"[HEALTH] Unhandled error checking {device.get('name')}: {e}")
