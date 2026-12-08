"""
Device Poller — periodically pings devices, checks SSH, AND monitors interface states.
Runs in a background thread via APScheduler.

New in this version:
  - After a successful SSH check, runs 'show ip interface brief' (IOS/NX-OS)
    or 'show interfaces terse' (JunOS) to get per-interface state.
  - Diffs against last known state stored in store.py.
  - Creates a "Link Down" alert when any interface transitions UP → DOWN.
  - Auto-resolves that alert when the interface comes back UP.
  - Broadcasts interface state snapshots via SSE so the UI updates live.
"""
import os
import re
import threading
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler

import store
from services import correlation, alert_policy
from services.ssh import test_connection, run_command
from services import optical, ownership
from services.snmp import test_snmp, get_interface_states as snmp_get_interface_states
import re as _re

from services import intervals as _iv
POLL_INTERVAL = _iv.get("POLL_INTERVAL", "30")   # seconds (CHECK_INTERVAL overrides)

_broadcast_fn = None
_scheduler    = None


def set_broadcast(fn):
    global _broadcast_fn
    _broadcast_fn = fn


def _emit(event_type: str, data: dict):
    # A policy-suppressed alert has no id and was never stored: don't show it live.
    if event_type == "alert:new" and (not data or data.get("suppressed")):
        return
    if _broadcast_fn:
        _broadcast_fn(event_type, data)


# ── Alert helpers ─────────────────────────────────────────────────────────────

def _create_alert_if_needed(device, severity, alert_type, description):
    if alert_policy.is_suppressed(device, alert_type):
        return None
    if store.alert_exists(device["id"], alert_type):
        store.reset_counter(device["id"], f"_ok:{alert_type}")
        return None
    # Debounce: require the fault on several consecutive polls
    if store.bump_counter(device["id"], f"_bad:{alert_type}") < store.ALERT_RAISE_AFTER:
        return None
    store.reset_counter(device["id"], f"_bad:{alert_type}")
    alert = correlation.raise_alert({
        "device_id":   device["id"],
        "device_name": device["name"],
        "severity":    severity,
        "type":        alert_type,
        "description": description,
        "status":      "new",
    })
    print(f"[POLLER] 🚨 Alert: [{severity}] {device['name']} — {alert_type}")
    _emit("alert:new", alert)
    return alert


def _create_interface_alert(device, iface_name, state="down"):
    """Raise a Link Down alert for a specific interface (down or admin-down)."""
    alert_type  = "Link Down"
    # Use a sub-type key so two different interfaces get separate alerts
    unique_type = f"Link Down: {iface_name}"
    if store.alert_exists(device["id"], unique_type):
        return None
    is_admin_down = state == "admin-down"
    alert = correlation.raise_alert({
        "device_id":    device["id"],
        "device_name":  device["name"],
        "severity":     "P1",
        "type":         alert_type,
        "subtype":      unique_type,
        "interface":    iface_name,
        "description":  (
            f"Interface {iface_name} was administratively shut down (admin-down) on {device['name']} ({device['ip']})"
            if is_admin_down else
            f"Interface {iface_name} is DOWN on {device['name']} ({device['ip']})"
        ),
        "status":       "new",
    })
    label = "ADMIN-DOWN (shutdown)" if is_admin_down else "DOWN"
    print(f"[POLLER] 🔴 Interface {label}: {device['name']} {iface_name}")
    _emit("alert:new", alert)
    return alert


def _resolve_interface_alert(device, iface_name):
    """Auto-resolve any active Link Down alert for this interface (down or admin-down)."""
    unique_type = f"Link Down: {iface_name}"
    for alert in store.get_all_alerts():
        if (alert["device_id"] == device["id"]
                and alert.get("subtype") == unique_type
                and alert["status"] != "resolved"):
            store.resolve_alert(alert["id"])
            _emit("alert:resolved", {"id": alert["id"]})
            print(f"[POLLER] ✅ Interface back up: {device['name']} {iface_name}")
            break


def _clear_reachability_alert(device, alert_type):
    """Auto-resolve a reachability alert (Device Unreachable / SSH Unreachable /
    SSH Unavailable (monitored via SNMP)) once the condition that raised it is
    no longer true. Without this, these alert types would never clear on
    their own — leaving the collector to re-raise a brand new alert (and a
    brand new ticket) every cycle for as long as the device stays down,
    since alert_exists() only suppresses re-raising while an unresolved
    alert already exists, and there was previously nothing to resolve one."""
    store.reset_counter(device["id"], f"_bad:{alert_type}")
    for alert in store.get_all_alerts():
        if (alert["device_id"] == device["id"]
                and alert["type"] == alert_type
                and alert["status"] != "resolved"):
            # Debounce: healthy on N consecutive polls before clearing
            if store.bump_counter(device["id"], f"_ok:{alert_type}") < store.ALERT_CLEAR_AFTER:
                continue
            store.reset_counter(device["id"], f"_ok:{alert_type}")
            store.resolve_alert(alert["id"])
            _emit("alert:resolved", {"id": alert["id"]})
            print(f"[POLLER] ✅ Cleared: {device['name']} — {alert_type}")


# ── Interface state parsing ───────────────────────────────────────────────────

def _parse_interfaces_ios(output: str) -> dict:
    """
    Parse 'show ip interface brief' output.
    Returns {iface_name: "up"|"down"|"admin-down"}.
    """
    states = {}
    for line in output.splitlines():
        # Typical line:
        # GigabitEthernet1   10.0.0.1   YES manual up     up
        # Loopback0          1.1.1.1    YES manual up     up
        # GigabitEthernet2   unassigned YES unset  administratively down down
        parts = line.split()
        if len(parts) < 2:
            continue
        iface = parts[0]
        # Skip header line
        if iface.lower() in ("interface", ""):
            continue
        # Last two tokens are (line-status, protocol-status)
        # We care about line status
        line_status    = parts[-2].lower() if len(parts) >= 2 else ""
        proto_status   = parts[-1].lower() if len(parts) >= 1 else ""
        admin_down     = "administratively" in line.lower()

        # IOS: "administratively down"; IOS-XR: "Shutdown" in the status column.
        if admin_down or "admin" in line_status or line_status == "shutdown":
            states[iface] = "admin-down"
        elif "down" in line_status or "down" in proto_status:
            states[iface] = "down"
        elif "up" in line_status:
            states[iface] = "up"
    return states


def _parse_interfaces_junos(output: str) -> dict:
    """
    Parse 'show interfaces terse' output.
    Returns {iface_name: "up"|"down"}.
    """
    states = {}
    for line in output.splitlines():
        # ge-0/0/0   up    up    inet  10.0.0.1/30
        # ge-0/0/1   up    down
        parts = line.split()
        if len(parts) < 3:
            continue
        iface = parts[0]
        if iface.lower() in ("interface", ""):
            continue
        # Skip sub-interfaces like ge-0/0/0.0
        if "." in iface and not iface.startswith("lo"):
            continue
        admin  = parts[1].lower()
        link   = parts[2].lower()
        if admin == "up" and link == "up":
            states[iface] = "up"
        elif admin == "up" and link == "down":
            states[iface] = "down"
        else:
            states[iface] = "admin-down"
    return states


def _parse_interfaces_nxos(output: str) -> dict:
    """
    Parse 'show interface status' output.
    Returns {iface_name: "up"|"down"}.
    """
    states = {}
    for line in output.splitlines():
        # Eth1/1    --         connected    1       full    1000  10/100/...
        # Eth1/2    --         notconnect   1
        parts = line.split()
        if not parts or parts[0].lower() in ("port", ""):
            continue
        iface  = parts[0]
        status = parts[2].lower() if len(parts) > 2 else ""
        if "connect" == status or status == "connected":
            states[iface] = "up"
        elif "notconnect" in status or "down" in status:
            states[iface] = "down"
        elif "disabled" in status:
            states[iface] = "admin-down"
    return states




def _parse_interfaces_eos(output: str) -> dict:
    """Parse Arista 'show interfaces status' (also lists L2 / unnumbered ports,
    unlike 'show ip interface brief'). The optional Name column can contain
    spaces, so find the status word instead of relying on a column index."""
    states = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0].lower() == "port":
            continue
        for tok in parts[1:]:
            t = tok.lower()
            if t == "connected":
                states[parts[0]] = "up"; break
            if t in ("notconnect", "errdisabled", "linkdown", "inactive"):
                states[parts[0]] = "down"; break
            if t == "disabled":
                states[parts[0]] = "admin-down"; break
    return states


def _parse_interfaces_srl(output: str) -> dict:
    """Parse Nokia SR Linux 'show interface brief' (boxed table). Columns are
    located by header name: Port / Admin State / Oper State."""
    states, cols = {}, None
    for line in output.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        low = [c.lower() for c in cells]
        if cols is None:
            if "admin state" in low and "oper state" in low:
                cols = {"name": 0, "admin": low.index("admin state"), "oper": low.index("oper state")}
            continue
        if len(cells) <= max(cols.values()) or not cells[cols["name"]]:
            continue
        name, admin, oper = cells[cols["name"]], cells[cols["admin"]].lower(), cells[cols["oper"]].lower()
        if admin in ("disable", "disabled"):
            states[name] = "admin-down"
        elif oper == "up":
            states[name] = "up"
        else:
            states[name] = "down"
    return states


def _record_interface_errors(device: dict, iface_name: str):
    """
    Pull error counters for a single interface via SSH and record as a metric.
    Called after interface state is known.  Silently swallows SSH errors.
    """
    try:
        dt = device.get("device_type", "cisco_ios")
        if "junos" in dt or "juniper" in dt:
            cmd = f"show interfaces {iface_name} detail | match error"
        elif "nxos" in dt:
            cmd = f"show interface {iface_name} counters errors"
        else:
            cmd = f"show interfaces {iface_name} | include error"

        out = run_command(device, cmd)
        # Sum all numeric error counts found on any line
        nums = [int(n) for n in _re.findall(r"\b(\d+)\b", out)]
        total_errors = sum(nums)
        store.record_metric(device["id"], iface_name, "error_rate", float(total_errors))
    except Exception:
        pass   # non-critical — metrics are best-effort


def _get_interface_states(device: dict) -> dict | None:
    """
    SSH into device, run the right command, return parsed interface states.
    Returns None if SSH fails (don't update state on error). If the command
    works but nothing could be parsed (unsupported command / unknown format),
    fall back to SNMP IF-MIB so link-down detection still works.
    """
    dt = (device.get("device_type") or "cisco_ios").lower()
    try:
        if "junos" in dt or "juniper" in dt:
            states = _parse_interfaces_junos(run_command(device, "show interfaces terse"))
        elif "nxos" in dt:
            states = _parse_interfaces_nxos(run_command(device, "show interface status"))
        elif "arista" in dt or "eos" in dt:
            states = _parse_interfaces_eos(run_command(device, "show interfaces status"))
        elif "nokia" in dt or "srl" in dt:
            states = _parse_interfaces_srl(run_command(device, "show interface brief"))
        else:
            states = _parse_interfaces_ios(run_command(device, "show ip interface brief"))
    except Exception as e:
        print(f"[POLLER] Interface poll failed for {device['name']}: {e}")
        return None

    if not states:
        print(f"[POLLER] {device['name']}: no interfaces parsed over SSH — trying SNMP IF-MIB")
        return snmp_get_interface_states(device) or states
    return states


# ── Main poll logic ───────────────────────────────────────────────────────────

def poll_device(device: dict):
    """Poll one device: reachability → SSH → interface states."""
    result = test_connection(device)

    # ── Reachability / SSH ─────────────────────────────────────────────────
    snmp_result = None
    if not result["reachable"]:
        status = "down"
        _create_alert_if_needed(
            device, "P1", "Device Unreachable",
            f"{device['name']} ({device['ip']}) not responding to ICMP"
        )
    elif not result["sshOk"]:
        # SSH failed (down, wrong port, ACL, etc) — fall back to SNMP before
        # giving up. A device can be perfectly healthy with SSH disabled.
        snmp_result = test_snmp(device)
        if snmp_result["reachable"]:
            status = "up"
            print(f"[POLLER] {device['name']}: SSH unavailable but SNMP confirms device is up "
                  f"(uptime {snmp_result['uptime_seconds']}s)")
            _create_alert_if_needed(
                device, "P3", "SSH Unavailable (monitored via SNMP)",
                f"SSH is down on {device['name']} ({result.get('error','unknown')}) — "
                f"falling back to SNMP for monitoring"
            )
            # Reachable again, just not over SSH — the harder failure modes
            # (fully unreachable, or SSH-down-with-no-SNMP-fallback) no
            # longer apply.
            _clear_reachability_alert(device, "Device Unreachable")
            _clear_reachability_alert(device, "SSH Unreachable")
        else:
            status = "degraded"
            # "SSH Unreachable" alert/ticket intentionally no longer raised.
            _clear_reachability_alert(device, "Device Unreachable")
    else:
        status = "up"
        # Fully healthy — clear every reachability alert type, including
        # the SNMP-fallback notice, since SSH itself is back.
        _clear_reachability_alert(device, "Device Unreachable")
        _clear_reachability_alert(device, "SSH Unreachable")
        _clear_reachability_alert(device, "SSH Unavailable (monitored via SNMP)")

    store.update_device_status(device["id"], status)
    _emit("device:status", {
        "id":      device["id"],
        "name":    device["name"],
        "status":  status,
        "latency": result.get("latency"),
        "via":     "snmp" if (snmp_result and snmp_result["reachable"]) else "ssh",
    })

    # ── Interface monitoring ────────────────────────────────────────────────
    if status == "up":
        if result["sshOk"]:
            new_states = _get_interface_states(device)
        else:
            # SSH is down for this device — use SNMP (IF-MIB) instead.
            new_states = snmp_get_interface_states(device)

        if new_states is None:
            return status

        prev_states = store.get_interface_states(device["id"])

        first_snapshot = not prev_states
        changed = []
        pending = store.get_health_state(device["id"], "_iface_pending", {}) or {}
        for iface, state in list(new_states.items()):
            prev = prev_states.get(iface)
            if prev == state:
                pending.pop(iface, None)
                continue
            # Debounce: a change on an already-known interface must be seen on
            # two consecutive polls before we act on it (filters SNMP/SSH blips).
            if prev is not None and pending.get(iface) != state:
                pending[iface] = state
                new_states[iface] = prev
                continue
            pending.pop(iface, None)

            changed.append({"interface": iface, "prev": prev, "state": state})
            optical.record_interface_change(device, iface, prev, state)   # link-flap detection

            # Trigger alert when interface goes down OR admin-down (shutdown).
            # On the very first snapshot of a device (startup/restart) every
            # intentionally shut-down port would look like a brand-new failure,
            # so admin-down ports are just recorded as the baseline then.
            if state in ("down", "admin-down") and prev in (None, "up"):
                # "notconnect" on Arista / NX-OS / SR Linux mostly means "nothing
                # plugged in" — on the very first snapshot treat those as the
                # baseline too, or every unused port would open a P1 ticket.
                dt_l = (device.get("device_type") or "").lower()
                unused_port_platform = any(k in dt_l for k in ("arista", "eos", "nxos", "nokia", "srl"))
                skip = first_snapshot and (state == "admin-down" or (state == "down" and unused_port_platform))
                if not skip:
                    _create_interface_alert(device, iface, state)

            # Resolve alert when interface comes back up from any down state
            elif state == "up" and prev in ("down", "admin-down"):
                _resolve_interface_alert(device, iface)

        store.set_health_state(device["id"], "_iface_pending", pending)

        # Always save latest snapshot
        store.set_interface_states(device["id"], new_states)

        # Record error counters as time-series metrics (best-effort, SSH only —
        # there's no standard SNMP OID wired up for this yet)
        if result["sshOk"]:
            for _iface in new_states:
                _record_interface_errors(device, _iface)

        # Broadcast a snapshot so the UI can show a live interface table
        _emit("interfaces:update", {
            "device_id":   device["id"],
            "device_name": device["name"],
            "interfaces":  new_states,
            "changed":     changed,
        })

    return status


def _safe_poll(device: dict):
    try:
        poll_device(device)
    except Exception as e:
        print(f"[POLLER] Error polling {device['name']}: {e}")


def run_poll_cycle():
    devices = store.get_all_devices()
    if not devices:
        return
    print(f"[POLLER] Polling {len(devices)} device(s)...")
    threads = []
    for device in devices:
        t = threading.Thread(target=_safe_poll, args=(device,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=30)


TOPOLOGY_INTERVAL = _iv.get("TOPOLOGY_POLL_INTERVAL", "300", heavy=True)   # seconds
OPTICAL_INTERVAL  = _iv.get("OPTICAL_POLL_INTERVAL", "60")      # seconds


def _run_topology_cycle():
    try:
        from services import topology
        topology.run_discovery_cycle()
    except Exception as e:
        print(f"[POLLER] Topology discovery cycle failed: {e}")


def _run_optical_cycle():
    try:
        optical.run_optical_cycle()
    except Exception as e:
        print(f"[POLLER] Optical cycle failed: {e}")


def _run_escalation_cycle():
    try:
        ownership.run_escalation_cycle()
    except Exception as e:
        print(f"[POLLER] Escalation cycle failed: {e}")


def start_poller(broadcast_fn):
    global _scheduler
    set_broadcast(broadcast_fn)

    _scheduler = BackgroundScheduler()
    _scheduler.add_job(run_poll_cycle, "interval", seconds=POLL_INTERVAL, id="poll_cycle",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(_run_topology_cycle, "interval", seconds=TOPOLOGY_INTERVAL, id="topology_cycle")
    _scheduler.add_job(_run_escalation_cycle, "interval", seconds=60, id="escalation_cycle",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(_run_optical_cycle, "interval", seconds=OPTICAL_INTERVAL, id="optical_cycle",
                       max_instances=1, coalesce=True)
    _scheduler.start()

    # Immediate first poll (topology waits for the first device poll cycle
    # to mark devices "up" so LLDP discovery has SSH-reachable targets)
    threading.Thread(target=run_poll_cycle, daemon=True).start()
    threading.Timer(15, lambda: threading.Thread(target=_run_topology_cycle, daemon=True).start()).start()
    print(f"[POLLER] Started — polling every {POLL_INTERVAL}s, LLDP topology every {TOPOLOGY_INTERVAL}s")


def stop_poller():
    if _scheduler:
        _scheduler.shutdown(wait=False)