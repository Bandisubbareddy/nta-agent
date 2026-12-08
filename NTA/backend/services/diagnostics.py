"""
AI Diagnostics Service — with auto-remediation for interface Link Down alerts.

New in this version:
  - run_diagnostic() detects Link Down alerts and calls _auto_remediate_interface()
    before (or instead of) pure AI analysis when SSH creds are available.
  - _auto_remediate_interface() streams every command it executes in real time
    so the UI can show a live command log.
  - Full AI root-cause analysis still runs after remediation so the ticket
    contains a proper RCA + confidence score.
"""
import os
import uuid
import re
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

import store
from services.ssh import get_diag_commands, run_commands, run_command, get_connection, disconnect, save_config
from services import protocols

MODEL   = "openai/gpt-oss-20b"
_client = None


def get_client():
    global _client
    if _client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not set. Add it to your .env file.")
        _client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    return _client


SYSTEM_PROMPT = """You are a Senior Network Operations AI agent with 15+ years of experience in:
- Cisco IOS-XE, IOS-XR, NX-OS (routers, switches, nexus, ASA)
- Juniper JunOS (MX-series routers, EX-series switches, QFX)
- Network protocols: BGP (iBGP/eBGP), OSPF, EIGRP, IS-IS, STP/RSTP, LACP, VXLAN, MPLS
- Troubleshooting: OSI model methodology, divide-and-conquer, follow-the-path

You will be given REAL CLI output from actual network devices. Analyse it carefully.

Your diagnostic output MUST follow this exact structure:

## 🔍 TRIAGE
Brief summary of the alert and your diagnostic plan.

## 📡 DISCOVERY
Show which commands you analysed and key findings from each.

## 🧠 ANALYSIS
Detailed technical analysis referencing specific values, counters, timestamps.

## 🎯 ROOT CAUSE
**Root Cause:** [One clear sentence]
**Confidence:** [0-100]%
**Evidence:** [Bullet points of supporting evidence from CLI output]

## 🔧 REMEDIATION
Exact CLI commands to fix the issue. Format as code blocks.
Label each block with the device and mode.
IMPORTANT: Only include a code block if there is a genuine, safe device-side
CLI fix. If the root cause is a false positive (e.g. a "physical" error/CRC
counter reported against a virtual interface like a loopback or tunnel,
which has no such counter), a monitoring/detection artifact, a device that
is completely unreachable (nothing to SSH into), or otherwise requires
manual/physical/on-site action rather than a config change — do NOT invent
commands. Instead write "No CLI remediation applicable — <one-sentence reason>."
as plain text, with no code fence, and describe the manual steps needed
in prose instead.

## ⚠️ IMPACT & RISK
Business impact of the issue and risk assessment of the fix.

Be specific, technical, and reference actual values from the CLI output."""


# ── Interface auto-remediation ─────────────────────────────────────────────────

# ── Fix-block sanity filter ──────────────────────────────────────────────────
# Defense in depth: even with the system prompt telling the model to skip
# fabricating commands when none genuinely apply, it can still occasionally
# wrap non-CLI content in a code fence — either invented pseudo-code (e.g.
# Python-style "if x == y: continue"), or boilerplate copied from a device
# session transcript (e.g. a config-mode banner) that isn't an actual fix.
# Both would otherwise get shown to an operator as "the fix" and, worse,
# could be sent to apply_remediation() and pushed to a real device.
_NON_CLI_MARKERS = (
    "enter configuration commands",   # leaked Cisco config-mode banner
    "end with cntl/z",
    "def ",                            # python-style pseudocode
    "return ",
    "print(",
)


def _looks_like_real_cli(block: str) -> bool:
    lowered = block.lower()
    if any(marker in lowered for marker in _NON_CLI_MARKERS):
        return False
    # Reject blocks that read like Python conditionals rather than CLI
    # (real IOS/JunOS/NX-OS config never uses "==" or a bare "continue").
    if re.search(r"==|:\s*$|^\s*continue\b", block, re.MULTILINE):
        return False
    return True


def _get_interface_name_from_alert(alert: dict) -> str | None:
    """Extract the interface name stored on the alert (set by poller.py)."""
    return alert.get("interface") or None


def _build_no_shutdown_commands(device: dict, iface: str) -> list[str]:
    """Return the exact IOS/NX-OS/JunOS commands to bring an interface up."""
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return [
            f"set interfaces {iface} enable",
            "commit and-quit",
        ]
    elif "nxos" in dt:
        return [
            f"interface {iface}",
            "no shutdown",
            "end",
            "copy running-config startup-config",
        ]
    elif "xr" in dt:
        # IOS-XR uses a candidate config + explicit commit, no "write memory"
        return [
            f"interface {iface}",
            "no shutdown",
            "commit",
            "end",
        ]
    else:
        # IOS / IOS-XE
        return [
            f"interface {iface}",
            "no shutdown",
            "end",
            "write memory",
        ]


# ── Discovery: find the affected resource from CLI output ──────────────────────

_BGP_PEER_RE = re.compile(r"^(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F]*:[0-9a-fA-F:.]+)$")


def _bgp_peer_states(output: str) -> dict:
    """{peer: established(bool)} from any vendor's BGP summary table."""
    res = {}
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) < 3 or not _BGP_PEER_RE.match(parts[0]):
            continue
        # IOS/XR/NX-OS/EOS end with a prefix count when Established, a state
        # word otherwise. JunOS ends with 'Establ'. 'inet.0:' style lines are
        # not peers (the old code mistook them for IPv6 neighbors).
        last = parts[-1]
        if last.isdigit() or last.lower().startswith("estab") or parts[-2].lower().startswith("estab"):
            res[parts[0]] = True
        else:
            res[parts[0]] = False
    return res


def _find_down_bgp_peer(cli_results: list[dict]) -> str | None:
    """Scan 'show bgp ... summary' output for a peer not in 'Established' state."""
    for r in cli_results:
        cmd = r["command"].lower()
        if "bgp" in cmd and "summary" in cmd:
            for peer, ok in _bgp_peer_states(r["output"]).items():
                if not ok:
                    return peer
    return None


_OSPF_STATE_WORD = re.compile(r"\b(full|2-?way|init|exstart|exchange|loading|attempt|down)\b", re.I)


def _ospf_rows(output: str) -> list:
    """[(neighbor_ip, state, interface)] for every neighbor line (IOS/XR/NX-OS/EOS/JunOS)."""
    rows = []
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) < 4 or not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", parts[0]):
            continue
        st = _OSPF_STATE_WORD.search(line)
        if not st:
            continue
        # JunOS: 'addr iface State id pri dead' (last column is the dead timer)
        iface = parts[1] if parts[-1].isdigit() else parts[-1]
        rows.append((parts[0], st.group(1).lower(), iface))
    return rows


def _find_flapped_ospf_neighbor(cli_results: list[dict]) -> dict | None:
    """Scan 'show ospf neighbor' output for a neighbor not in FULL state.
    Returns {'neighbor_id': ..., 'interface': ...} or None."""
    for r in cli_results:
        cmd = r["command"].lower()
        if "ospf" in cmd and "neighbor" in cmd:
            for ip, state, iface in _ospf_rows(r["output"]):
                if state != "full":
                    return {"neighbor_id": ip, "interface": iface}
    return None


def _find_error_interface(cli_results: list[dict]) -> str | None:
    """Scan interface accounting/error output for an interface with a nonzero error count."""
    candidate_iface = None
    for r in cli_results:
        out = r["output"] or ""
        cmd = r["command"].lower()
        if "interface" not in cmd:
            continue
        current_iface = None
        for line in out.splitlines():
            m = re.match(r"^(\S*(?:Ethernet|Eth|GigE|Gi|Te|Hu|Fo|Loopback|Lo)\S*)\s", line)
            if m:
                current_iface = m.group(1)
                if _is_virtual_interface(current_iface):
                    # Loopback/Tunnel/Vlan/Null interfaces have no physical
                    # layer — there's no real CRC/input/output error counter
                    # to speak of, so any "errors" line matched here is
                    # noise (e.g. a stale/zeroed counter row), not a fault.
                    current_iface = None
                    continue
            err_m = re.search(
                r"(?:input errors|output errors|CRC|runts|giants|errors)\D*?(\d+)",
                line, re.IGNORECASE,
            )
            if err_m and current_iface:
                try:
                    if int(err_m.group(1)) > 0:
                        return current_iface
                except ValueError:
                    pass
            if current_iface:
                candidate_iface = current_iface
    return candidate_iface


_VIRTUAL_IFACE_RE = re.compile(r"^(Loopback|Lo|Tunnel|Tu|Vlan|Null|Nu|Nve)\d*", re.IGNORECASE)


def _is_virtual_interface(iface: str) -> bool:
    """True for interfaces with no physical layer (loopback, tunnel, SVI,
    null, nve) — these can't have real CRC/physical error counters, so they
    should never trigger a physical "Interface Errors" alert."""
    return bool(_VIRTUAL_IFACE_RE.match(iface or ""))


# ── Per-issue-type remediation command builders ─────────────────────────────────

def _build_bgp_clear_commands(device: dict, peer_ip: str, hard: bool = True) -> list[str]:
    """Reset a BGP session. The peer being fixed here is already NOT Established,
    so a hard reset is harmless and is what actually restarts it — a 'soft'
    clear only re-sends routes on a session that is already up."""
    dt = device.get("device_type", "cisco_ios")
    soft = " soft" if not hard else ""
    if "junos" in dt or "juniper" in dt:
        return [f"clear bgp neighbor {peer_ip}{soft}"]
    elif "xr" in dt:
        return [f"clear bgp ipv4 unicast {peer_ip}{soft}"]
    elif "nxos" in dt:
        return [f"clear bgp {peer_ip}{soft}"]
    else:
        return [f"clear ip bgp {peer_ip}{soft}"]


def _build_ospf_fix_commands(device: dict, iface: str) -> list[str]:
    """Re-enable an interface participating in a stuck OSPF adjacency.
    Toggling the interface forces OSPF to renegotiate, which resolves
    many transient MTU/timer/state mismatches."""
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return [
            f"set interfaces {iface} disable",
            "commit",
            f"delete interfaces {iface} disable",
            "commit and-quit",
        ]
    elif "xr" in dt:
        return [
            f"interface {iface}",
            "shutdown",
            "commit",
            "no shutdown",
            "commit",
            "end",
        ]
    elif "nxos" in dt:
        return [
            f"interface {iface}",
            "shutdown",
            "no shutdown",
            "end",
            "copy running-config startup-config",
        ]
    else:
        return [
            f"interface {iface}",
            "shutdown",
            "no shutdown",
            "end",
            "write memory",
        ]


def _build_error_clear_commands(device: dict, iface: str) -> list[str]:
    """Clear interface error counters and bounce the interface to recover
    from errdisable / CRC-error storms."""
    dt = device.get("device_type", "cisco_ios")
    if "junos" in dt or "juniper" in dt:
        return [f"clear interfaces statistics {iface}"]
    elif "xr" in dt:
        return [
            f"clear counters {iface}",
            f"interface {iface}",
            "shutdown",
            "commit",
            "no shutdown",
            "commit",
            "end",
        ]
    elif "nxos" in dt:
        return [
            f"clear counters interface {iface}",
            f"interface {iface}",
            "shutdown",
            "no shutdown",
            "end",
        ]
    else:
        return [
            f"clear counters {iface}",
            f"interface {iface}",
            "shutdown",
            "no shutdown",
            "end",
            "write memory",
        ]


def _auto_remediate_interface(device: dict, alert: dict, iface: str, on_stream) -> dict:
    """
    Bring up a downed interface.
    Streams every command + output via on_stream so the UI shows live progress.
    Returns a summary dict.
    """
    on_stream({
        "type":    "remediation_start",
        "message": f"Auto-remediating: bringing interface {iface} up on {device['name']}",
    })

    # 1. Verify current state first
    on_stream({"type": "remediation_step", "message": "Step 1 — Verifying interface state..."})
    dt       = device.get("device_type", "cisco_ios")
    is_junos = "junos" in dt or "juniper" in dt
    is_nxos  = "nxos" in dt

    check_cmd = (
        f"show interfaces {iface} terse" if is_junos
        else f"show interface {iface}" if is_nxos
        else f"show interfaces {iface}"
    )

    try:
        check_output = run_command(device, check_cmd)
        on_stream({
            "type":    "remediation_cmd",
            "command": check_cmd,
            "output":  check_output,
            "status":  "ok",
        })
    except Exception as e:
        on_stream({
            "type":    "remediation_cmd",
            "command": check_cmd,
            "output":  str(e),
            "status":  "error",
        })
        check_output = ""

    # 2. Apply no shutdown (config mode)
    on_stream({"type": "remediation_step", "message": f"Step 2 — Applying 'no shutdown' to {iface}..."})

    fix_commands = _build_no_shutdown_commands(device, iface)
    applied      = []
    error_seen   = False

    try:
        conn = get_connection(device)
        # For IOS/NX-OS, send as config set; for JunOS use individual commands
        if is_junos:
            for cmd in fix_commands:
                try:
                    out = conn.send_command(cmd, expect_string=r"[\$%#>]", read_timeout=15)
                    applied.append({"command": cmd, "output": out, "status": "ok"})
                    on_stream({
                        "type":    "remediation_cmd",
                        "command": cmd,
                        "output":  out,
                        "status":  "ok",
                    })
                except Exception as e:
                    applied.append({"command": cmd, "output": str(e), "status": "error"})
                    on_stream({
                        "type":    "remediation_cmd",
                        "command": cmd,
                        "output":  str(e),
                        "status":  "error",
                    })
                    error_seen = True
        else:
            # IOS / NX-OS — send_config_set handles entering/exiting config mode
            out = conn.send_config_set(fix_commands[:-1])  # exclude 'write memory'/'copy run start'
            for cmd in fix_commands[:-1]:
                on_stream({
                    "type":    "remediation_cmd",
                    "command": cmd,
                    "output":  "(config mode)",
                    "status":  "ok",
                })
            applied += [{"command": c, "output": "(config mode)", "status": "ok"} for c in fix_commands[:-1]]

            # Save config
            save_cmd = fix_commands[-1]
            try:
                save_out = save_config(conn, dt)
                applied.append({"command": save_cmd, "output": save_out, "status": "ok"})
                on_stream({
                    "type":    "remediation_cmd",
                    "command": save_cmd,
                    "output":  save_out,
                    "status":  "ok",
                })
            except Exception as e:
                applied.append({"command": save_cmd, "output": str(e), "status": "error"})
                on_stream({
                    "type":    "remediation_cmd",
                    "command": save_cmd,
                    "output":  str(e),
                    "status":  "error",
                })

    except Exception as e:
        error_seen = True
        on_stream({
            "type":    "remediation_error",
            "message": f"Config mode failed: {e}",
        })

    # 3. Verify interface is now up
    on_stream({"type": "remediation_step", "message": "Step 3 — Verifying interface is now UP..."})

    # The config-mode transitions above (esp. IOS-XR: global config ->
    # commit -> a separate 'end') can leave the pooled connection's prompt
    # matcher out of sync. Evict it here so the verification command below
    # — and any command run afterward (e.g. from the manual console) —
    # opens a clean, freshly-synced session instead of risking a Netmiko
    # "Pattern not detected" timeout on a confused connection.
    disconnect(device["id"])

    import time
    time.sleep(2)   # brief pause for interface to come up

    try:
        verify_output = run_command(device, check_cmd)
        is_up = ("up" in verify_output.lower() and "down" not in verify_output.lower()[:100])
        on_stream({
            "type":    "remediation_cmd",
            "command": check_cmd,
            "output":  verify_output,
            "status":  "ok",
        })
    except Exception as e:
        verify_output = str(e)
        is_up         = False
        on_stream({
            "type":    "remediation_cmd",
            "command": check_cmd,
            "output":  str(e),
            "status":  "error",
        })

    success = is_up and not error_seen
    on_stream({
        "type":    "remediation_complete",
        "success": success,
        "message": (
            f"✅ Interface {iface} is now UP — configuration saved."
            if success
            else f"⚠️  Remediation attempted but interface state unclear — manual verification recommended."
        ),
    })

    return {
        "success":      success,
        "commands":     applied,
        "check_before": check_output,
        "check_after":  verify_output,
    }


# ── Generic post-discovery remediation (BGP / OSPF / Error Spike) ──────────────

def _run_fix_commands(device: dict, fix_commands: list[str], on_stream) -> tuple[list[dict], bool]:
    """Send a list of config/exec commands to the device, streaming each one.
    Returns (applied_commands, error_seen)."""
    dt       = device.get("device_type", "cisco_ios")
    is_junos = "junos" in dt or "juniper" in dt
    applied    = []
    error_seen = False

    try:
        conn = get_connection(device)
        if is_junos:
            for cmd in fix_commands:
                try:
                    out = conn.send_command(cmd, expect_string=r"[\$%#>]", read_timeout=15)
                    applied.append({"command": cmd, "output": out, "status": "ok"})
                    on_stream({"type": "remediation_cmd", "command": cmd, "output": out, "status": "ok"})
                except Exception as e:
                    applied.append({"command": cmd, "output": str(e), "status": "error"})
                    on_stream({"type": "remediation_cmd", "command": cmd, "output": str(e), "status": "error"})
                    error_seen = True
        else:
            # Separate exec-mode "clear ..." commands from config-mode commands.
            i = 0
            while i < len(fix_commands):
                cmd = fix_commands[i]
                if cmd.strip().lower().startswith("clear "):
                    try:
                        out = conn.send_command(cmd, read_timeout=20)
                        applied.append({"command": cmd, "output": out, "status": "ok"})
                        on_stream({"type": "remediation_cmd", "command": cmd, "output": out, "status": "ok"})
                    except Exception as e:
                        applied.append({"command": cmd, "output": str(e), "status": "error"})
                        on_stream({"type": "remediation_cmd", "command": cmd, "output": str(e), "status": "error"})
                        error_seen = True
                    i += 1
                    continue

                # Collect a contiguous block of config-mode commands (up to a save/end command)
                block = []
                while i < len(fix_commands) and fix_commands[i].strip().lower() not in (
                    "write memory", "copy running-config startup-config",
                ):
                    block.append(fix_commands[i])
                    i += 1

                if block:
                    try:
                        conn.send_config_set(block)
                        for c in block:
                            applied.append({"command": c, "output": "(config mode)", "status": "ok"})
                            on_stream({"type": "remediation_cmd", "command": c, "output": "(config mode)", "status": "ok"})
                    except Exception as e:
                        error_seen = True
                        on_stream({"type": "remediation_error", "message": f"Config mode failed: {e}"})

                # Trailing save command, if present
                if i < len(fix_commands):
                    save_cmd = fix_commands[i]
                    try:
                        save_out = save_config(conn, dt)
                        applied.append({"command": save_cmd, "output": save_out, "status": "ok"})
                        on_stream({"type": "remediation_cmd", "command": save_cmd, "output": save_out, "status": "ok"})
                    except Exception as e:
                        applied.append({"command": save_cmd, "output": str(e), "status": "error"})
                        on_stream({"type": "remediation_cmd", "command": save_cmd, "output": str(e), "status": "error"})
                    i += 1

    except Exception as e:
        error_seen = True
        on_stream({"type": "remediation_error", "message": f"Connection failed: {e}"})
    finally:
        # Same rationale as _auto_remediate_interface: config-mode mode
        # transitions can leave the pooled connection's prompt matcher out
        # of sync. Evict it so the verification step that follows (and any
        # later command on this device) starts from a clean session.
        disconnect(device["id"])

    return applied, error_seen


def _auto_remediate_bgp(device: dict, cli_results: list[dict], on_stream) -> dict | None:
    """Detect and clear a down BGP peer session found in discovery output."""
    peer_ip = _find_down_bgp_peer(cli_results)
    if not peer_ip:
        return None

    on_stream({
        "type":    "remediation_start",
        "message": f"Auto-remediating: clearing BGP session with {peer_ip} on {device['name']}",
    })
    on_stream({"type": "remediation_step", "message": f"Step 1 — Resetting BGP peer {peer_ip} (it is not Established)..."})

    fix_commands = _build_bgp_clear_commands(device, peer_ip)
    applied, error_seen = _run_fix_commands(device, fix_commands, on_stream)

    on_stream({"type": "remediation_step", "message": "Step 2 — Verifying BGP session state..."})
    import time
    time.sleep(2)
    verify_cmd = fix_commands[0].replace("clear", "show").split()[0:1]
    bgp_cmd = _first_cmd(device, "BGP Session Down", "bgp", "summary") or "show bgp summary"
    try:
        verify_output = run_command(device, bgp_cmd)
        # Established only if the peer is listed AND shows a prefix count / Estab
        is_up = _bgp_peer_states(verify_output).get(peer_ip) is True
        on_stream({"type": "remediation_cmd", "command": bgp_cmd, "output": verify_output, "status": "ok"})
    except Exception as e:
        verify_output, is_up = str(e), False
        on_stream({"type": "remediation_cmd", "command": bgp_cmd, "output": str(e), "status": "error"})

    success = is_up and not error_seen
    on_stream({
        "type":    "remediation_complete",
        "success": success,
        "message": (
            f"✅ BGP session with {peer_ip} re-established."
            if success
            else "⚠️  BGP soft-clear sent — session state unclear, manual verification recommended."
        ),
    })
    return {"success": success, "commands": applied, "check_before": "", "check_after": verify_output,
            "target": peer_ip}


def _auto_remediate_ospf(device: dict, cli_results: list[dict], on_stream, alert: dict | None = None) -> dict | None:
    """Detect a non-FULL OSPF neighbor and bounce its interface to force renegotiation.
    If the neighbor has vanished from the table altogether (adjacency fully cut)
    there is no row to read, so fall back to the interface the alert recorded."""
    neighbor = _find_flapped_ospf_neighbor(cli_results)
    if not neighbor and alert and alert.get("interface") and not _is_virtual_interface(alert["interface"]):
        m = re.search(r"neighbor\s+(\d+\.\d+\.\d+\.\d+)", alert.get("description", ""))
        neighbor = {"neighbor_id": m.group(1) if m else "(vanished)", "interface": alert["interface"]}
    if not neighbor:
        return None
    iface = neighbor["interface"]

    on_stream({
        "type":    "remediation_start",
        "message": f"Auto-remediating: resetting OSPF adjacency with {neighbor['neighbor_id']} via {iface} on {device['name']}",
    })
    on_stream({"type": "remediation_step", "message": f"Step 1 — Bouncing interface {iface} to renegotiate OSPF..."})

    fix_commands = _build_ospf_fix_commands(device, iface)
    applied, error_seen = _run_fix_commands(device, fix_commands, on_stream)

    on_stream({"type": "remediation_step", "message": "Step 2 — Verifying OSPF neighbor state..."})
    import time
    time.sleep(3)
    ospf_cmd = _first_cmd(device, "OSPF Neighbor Flap", "ospf", "neighbor") or "show ospf neighbor"
    try:
        verify_output = run_command(device, ospf_cmd)
        rows = [r for r in _ospf_rows(verify_output) if r[0] == neighbor["neighbor_id"]]
        is_full = bool(rows) and all(st == "full" for _, st, _ in rows)
        on_stream({"type": "remediation_cmd", "command": ospf_cmd, "output": verify_output, "status": "ok"})
    except Exception as e:
        verify_output, is_full = str(e), False
        on_stream({"type": "remediation_cmd", "command": ospf_cmd, "output": str(e), "status": "error"})

    success = is_full and not error_seen
    on_stream({
        "type":    "remediation_complete",
        "success": success,
        "message": (
            f"✅ OSPF neighbor {neighbor['neighbor_id']} is now FULL."
            if success
            else "⚠️  Interface bounced — OSPF neighbor state unclear, manual verification recommended."
        ),
    })
    return {"success": success, "commands": applied, "check_before": "", "check_after": verify_output,
            "target": iface}


def _auto_remediate_error_interface(device: dict, cli_results: list[dict], on_stream) -> dict | None:
    """Detect an interface with nonzero error counters, clear counters and bounce it."""
    iface = _find_error_interface(cli_results)
    if not iface:
        return None

    on_stream({
        "type":    "remediation_start",
        "message": f"Auto-remediating: clearing error counters and resetting {iface} on {device['name']}",
    })
    on_stream({"type": "remediation_step", "message": f"Step 1 — Clearing counters and bouncing {iface}..."})

    fix_commands = _build_error_clear_commands(device, iface)
    applied, error_seen = _run_fix_commands(device, fix_commands, on_stream)

    on_stream({"type": "remediation_step", "message": f"Step 2 — Verifying {iface} error counters..."})
    import time
    time.sleep(2)
    check_cmd = f"show interfaces {iface}"
    try:
        verify_output = run_command(device, check_cmd)
        on_stream({"type": "remediation_cmd", "command": check_cmd, "output": verify_output, "status": "ok"})
    except Exception as e:
        verify_output = str(e)
        on_stream({"type": "remediation_cmd", "command": check_cmd, "output": str(e), "status": "error"})

    success = not error_seen
    on_stream({
        "type":    "remediation_complete",
        "success": success,
        "message": (
            f"✅ Counters cleared and {iface} reset."
            if success
            else "⚠️  Remediation attempted — manual verification recommended."
        ),
    })
    return {"success": success, "commands": applied, "check_before": "", "check_after": verify_output,
            "target": iface}





# ── New protocol alerts: IS-IS / LDP / BFD / monitoring blind spot / routes ─────

def _first_cmd(device: dict, issue_type: str, *words: str) -> str | None:
    return next((c for c in get_diag_commands(device, issue_type)
                 if all(w in c.lower() for w in words)), None)


# Session-level resets (exec mode, no config change). Platforms not listed here
# skip straight to the interface bounce. Verify the syntax on your releases.
_SOFT_RESET = {
    "isis": {"ios": ["clear clns neighbors"], "junos": ["clear isis adjacency"], "nxos": ["clear isis adjacency *"]},
    "ldp":  {"ios": ["clear mpls ldp neighbor {peer}"], "xr": ["clear mpls ldp neighbor {peer}"],
             "junos": ["clear ldp session {peer}"], "nxos": ["clear mpls ldp neighbor {peer}"]},
    "bfd":  {},      # BFD has no useful reset: it follows the interface / the protocol it protects
}
_PROTO_FOR_ALERT = {
    protocols.T_ISIS: ("isis", protocols.parse_isis, "IS-IS adjacency"),
    protocols.T_LDP:  ("ldp",  protocols.parse_ldp,  "LDP session"),
    protocols.T_BFD:  ("bfd",  protocols.parse_bfd,  "BFD session"),
}


def _exec_ok(device: dict, cmd: str, on_stream) -> tuple[str, bool]:
    """Run one exec command, stream it, and treat a CLI error message as a failure."""
    try:
        out = run_command(device, cmd)
        ok = not protocols.looks_like_cli_error(out)
    except Exception as e:
        out, ok = str(e), False
    on_stream({"type": "remediation_cmd", "command": cmd, "output": out, "status": "ok" if ok else "error"})
    return out, ok


def _proto_state(device: dict, show_cmd: str, parser, osk: str) -> tuple[dict | None, str]:
    try:
        out = run_command(device, show_cmd)
    except Exception as e:
        return None, str(e)
    if not out or protocols.looks_like_cli_error(out):
        return None, out or ""
    return parser(out, osk), out


def _auto_remediate_protocol(device: dict, alert: dict, on_stream) -> dict | None:
    """IS-IS / LDP / BFD: re-read the state first (it may have recovered by itself),
    then reset the session, then — only if that did not help and the interface is
    known — bounce the interface. Every step is verified against the parsed table
    (not a keyword search) and streamed to the UI."""
    proto, parser, label = _PROTO_FOR_ALERT[alert["type"]]
    osk = protocols.os_key(device)
    show = protocols.CMDS[proto].get(osk)
    if not show:
        return None
    m = re.search(r"neighbor\s+(\S+)", alert.get("description", ""))
    target = m.group(1) if m else ""
    iface = alert.get("interface") or ""

    on_stream({"type": "remediation_start", "message": f"Auto-remediating: {label} on {device['name']}"})
    on_stream({"type": "remediation_step", "message": "Step 1 — Re-reading current state..."})
    before, before_out = _proto_state(device, show, parser, osk)
    on_stream({"type": "remediation_cmd", "command": show, "output": before_out,
               "status": "ok" if before is not None else "error"})
    if before is None:
        on_stream({"type": "remediation_complete", "success": False,
                   "message": f"⚠️  Could not read {label} state — check SSH access and the command syntax."})
        return {"success": False, "commands": [], "check_before": before_out, "check_after": before_out, "target": target}

    def all_good(state: dict) -> bool:
        if any(not v["up"] for v in state.values()):
            return False
        return (not target) or (state.get(target, {}).get("up", False))

    applied: list = []
    if all_good(before):
        on_stream({"type": "remediation_complete", "success": True,
                   "message": f"✅ {label} is already up again — no change needed (it recovered on its own)."})
        return {"success": True, "commands": [], "check_before": before_out, "check_after": before_out, "target": target}

    def verify(wait: float = 3.0, tries: int = 4) -> tuple[bool, str]:
        import time
        out = ""
        for _ in range(tries):
            time.sleep(wait)
            st, out = _proto_state(device, show, parser, osk)
            if st is not None and all_good(st):
                return True, out
        return False, out

    # Step 2 — session reset
    resets = [c.format(peer=target if re.match(r"^[\w.:\-]+$", target or "") and target else "*")
              for c in _SOFT_RESET[proto].get(osk, [])]
    if resets:
        on_stream({"type": "remediation_step", "message": f"Step 2 — Resetting the {label} session..."})
        for c in resets:
            out, ok = _exec_ok(device, c, on_stream)
            applied.append({"command": c, "output": out, "status": "ok" if ok else "error"})
        good, after_out = verify()
        if good:
            on_stream({"type": "remediation_complete", "success": True, "message": f"✅ {label} is up after the reset."})
            return {"success": True, "commands": applied, "check_before": before_out, "check_after": after_out, "target": target}
    else:
        after_out = before_out

    # Step 3 — interface bounce (only with a known, physical interface)
    if iface and not _is_virtual_interface(iface) and os.getenv("AUTO_BOUNCE_INTERFACE", "1") == "1":
        on_stream({"type": "remediation_step", "message": f"Step 3 — Bouncing interface {iface} to restart {label}..."})
        cmds = _build_ospf_fix_commands(device, iface)
        done, err = _run_fix_commands(device, cmds, on_stream)
        applied += done
        good, after_out = verify(wait=4.0, tries=5)
        on_stream({"type": "remediation_complete", "success": good and not err,
                   "message": (f"✅ {label} is up after bouncing {iface}." if good and not err
                               else f"⚠️  {label} is still down after bouncing {iface} — the fault is on the far side or in "
                                    f"config (timers/auth/MTU/address-family). Manual action needed.")})
        return {"success": good and not err, "commands": applied, "check_before": before_out,
                "check_after": after_out, "target": target}

    on_stream({"type": "remediation_complete", "success": False,
               "message": f"⚠️  {label} is still down and no safe automatic step remains — see the manual steps."})
    return {"success": False, "commands": applied, "check_before": before_out, "check_after": after_out, "target": target}


def _auto_remediate_monitoring(device: dict, alert: dict, on_stream) -> dict:
    """'Monitoring Check Failed': the device answers ping but the CLI cannot be read.
    Drop the pooled (probably dead) SSH session, reconnect from scratch, and prove a
    command works again. The alert then clears itself on the next routing cycle."""
    from services.ssh import test_connection
    on_stream({"type": "remediation_start", "message": f"Auto-remediating: restoring CLI access to {device['name']}"})
    on_stream({"type": "remediation_step", "message": "Step 1 — Dropping the old SSH session and reconnecting..."})
    disconnect(device["id"])
    res = test_connection(device)
    applied = [{"command": "(reconnect SSH)", "output": str(res), "status": "ok" if res.get("sshOk") else "error"}]
    on_stream({"type": "remediation_cmd", "command": "(reconnect SSH)", "output": str(res),
               "status": "ok" if res.get("sshOk") else "error"})
    if not res.get("sshOk"):
        reason = res.get("error") or "SSH could not be established"
        hint = ("credentials are wrong — fix them under Devices → Edit" if "auth" in reason.lower()
                else "the VTY/SSH service or an ACL is blocking this server" if "timeout" in reason.lower()
                else "see the manual steps")
        on_stream({"type": "remediation_complete", "success": False,
                   "message": f"⚠️  Still cannot log in: {reason}. Likely cause: {hint}."})
        return {"success": False, "commands": applied, "check_before": "", "check_after": reason}

    on_stream({"type": "remediation_step", "message": "Step 2 — Proving a command works..."})
    probe = (get_diag_commands(device, "Device Unreachable") or ["show version"])[0]
    out, ok = _exec_ok(device, probe, on_stream)
    ok = ok and bool(out and out.strip())
    applied.append({"command": probe, "output": out, "status": "ok" if ok else "error"})
    on_stream({"type": "remediation_complete", "success": ok,
               "message": ("✅ CLI access restored — protocol monitoring resumes and the alert clears on the next cycle."
                           if ok else "⚠️  Login works but commands return nothing — check the user's privilege level / "
                                      "'terminal length' / authorization (AAA) on the device.")})
    return {"success": ok, "commands": applied, "check_before": "", "check_after": out}


def _auto_check_routes(device: dict, alert: dict, on_stream) -> dict | None:
    """'Route Table Change' / 'Route Missing': nothing safe to configure, but re-measure now
    so a self-healed change is reported as such and a real one shows exactly what moved."""
    osk = protocols.os_key(device)
    on_stream({"type": "remediation_start", "message": f"Re-checking the route table on {device['name']}"})
    if alert["type"] == protocols.T_ROUTES:
        cmd = protocols.CMDS["route_summary"].get(osk)
        out, ok = _exec_ok(device, cmd, on_stream) if cmd else ("", False)
        cur = protocols.parse_route_summary(out, osk) if ok else None
        if cur is None:
            on_stream({"type": "remediation_complete", "success": False,
                       "message": "⚠️  Could not read the route summary."})
            return None
        base = protocols.memory.dev(device["id"])["routes"].get("baseline")
        problems, _sev = protocols.route_deviation(base, cur) if base else ([], "P2")
        if not problems:
            on_stream({"type": "remediation_complete", "success": True,
                       "message": f"✅ Route count is back to normal ({cur['total']} routes) — the alert will clear itself."})
            return {"success": True, "commands": [{"command": cmd, "output": out, "status": "ok"}],
                    "check_before": "", "check_after": out}
        on_stream({"type": "remediation_complete", "success": False,
                   "message": "⚠️  Still different from normal: " + "; ".join(problems) +
                              ". If this change is intended, accept it as the new baseline "
                              "(POST /api/protocols/<device>/routes/accept)."})
        return {"success": False, "commands": [{"command": cmd, "output": out, "status": "ok"}],
                "check_before": "", "check_after": out}
    # Route Missing — look the required prefixes up again
    missing = []
    applied = []
    for prefix in (device.get("expected_routes") or [])[:protocols.MAX_EXPECTED_ROUTES]:
        cmd = protocols.route_lookup_command(osk, str(prefix))
        if not cmd:
            continue
        out, ok = _exec_ok(device, cmd, on_stream)
        applied.append({"command": cmd, "output": out, "status": "ok" if ok else "error"})
        if ok and protocols.route_missing(out, osk):
            missing.append(str(prefix))
    if not missing:
        on_stream({"type": "remediation_complete", "success": True,
                   "message": "✅ All required routes are present again — the alert will clear itself."})
    else:
        on_stream({"type": "remediation_complete", "success": False,
                   "message": f"⚠️  Still missing: {', '.join(missing)}. Check the BGP/OSPF/IS-IS sessions that "
                              f"should deliver them (open alerts on this device and its neighbors)."})
    return {"success": not missing, "commands": applied, "check_before": "", "check_after": ""}


def run_diagnostic(device: dict, alert: dict, on_stream, on_command_result=None):
    """
    Run full diagnostic + optional auto-remediation for interface alerts.

    Flow for Link Down alerts (when SSH creds exist):
      1. Detect interface name from alert
      2. Auto-remediate (no shutdown) — streams every command live
      3. Run CLI discovery commands
      4. Stream AI analysis
      5. Create ticket with full report

    For all other alerts: standard AI analysis only.
    """
    session_id = str(uuid.uuid4())
    store.create_diag_session(session_id, alert["id"], device["id"])
    on_stream({"type": "session_start", "sessionId": session_id})

    remediation_result = None
    is_link_down       = alert.get("type") == "Link Down"
    iface              = _get_interface_name_from_alert(alert) if is_link_down else None
    has_ssh            = bool(device.get("ssh_user"))

    # Alert types that mean "we already tried to reach this device and
    # couldn't" — running SSH discovery commands against it here is
    # guaranteed to fail too (stale-socket errors, missing SSH banner,
    # prompt-not-detected timeouts) and only adds noise/delay. Skip
    # straight to AI analysis using the alert context alone.
    is_known_unreachable = alert.get("type") in ("Device Unreachable", "SSH Unreachable") \
        or device.get("status") == "down"

    # ── Step 1: Auto-remediation (Link Down only) ─────────────────────────────
    if is_link_down and iface and has_ssh:
        on_stream({
            "type":  "step",
            "step":  1,
            "label": f"Auto-remediating interface {iface} on {device['name']}...",
        })
        remediation_result = _auto_remediate_interface(device, alert, iface, on_stream)
    elif alert.get("type") == protocols.T_BLIND and has_ssh and not is_known_unreachable:
        on_stream({"type": "step", "step": 1, "label": f"Restoring CLI access to {device['name']}..."})
        remediation_result = _auto_remediate_monitoring(device, alert, on_stream)
    elif is_known_unreachable:
        on_stream({
            "type":  "step",
            "step":  1,
            "label": f"{device['name']} is already confirmed unreachable — skipping SSH.",
        })
    else:
        on_stream({
            "type":  "step",
            "step":  1,
            "label": "Connecting to device and running diagnostics...",
        })

    # ── Step 2: CLI discovery ─────────────────────────────────────────────────
    cli_results = []

    if is_known_unreachable:
        # Don't bother opening/reusing an SSH session — the triggering
        # alert already proves the device didn't answer ICMP/SSH. Attempting
        # commands here would just surface confusing low-level errors
        # (stale socket, missing SSH banner, prompt-not-detected) that are
        # symptoms of the same root cause, not new information.
        on_stream({
            "type":  "step",
            "step":  2,
            "label": "Skipping CLI discovery — device is unreachable.",
        })
        on_stream({
            "type":    "cli_error",
            "error": (
                f"Skipped SSH discovery: {device['name']} is already flagged "
                f"{alert.get('type')} (unreachable). Proceeding with alert "
                f"context only."
            ),
        })
        # Evict any pooled connection for this device so the *next* diagnosis
        # (once it's actually back up) doesn't try to reuse a dead socket.
        disconnect(device["id"])
    else:
        on_stream({"type": "step", "step": 2, "label": "Running discovery commands..."})

        commands = get_diag_commands(device, alert["type"])

        try:
            def _prog(result):
                cli_results.append(result)
                on_stream({"type": "cli_result", **result})
                if on_command_result:
                    on_command_result(result)
            run_commands(device, commands, on_progress=_prog)
        except Exception as e:
            on_stream({
                "type":  "cli_error",
                "error": f"SSH connection failed: {e}. Proceeding with alert context only.",
            })

        # ── Step 2a: NETCONF supplement (only for devices with it enabled) ──
        # Fills the diagram's "Show/API/NETCONF" box — adds structured YANG
        # state alongside the screen-scraped `show` output above, when
        # available. Never blocks the flow: any failure just means the AI
        # gets CLI-only context, same as it did before this existed.
        if device.get("netconf_enabled"):
            from services import netconf
            if netconf.is_available():
                on_stream({"type": "step", "step": 2, "label": "Fetching NETCONF device state..."})
                nc_result = netconf.get_device_state(device)
                if nc_result["ok"]:
                    cli_results.append({
                        "command": "NETCONF <get> (ietf-interfaces)",
                        "output":  nc_result["xml"],
                    })
                    on_stream({"type": "cli_result", "command": "NETCONF <get>", "output": nc_result["xml"]})
                else:
                    on_stream({
                        "type": "cli_error",
                        "error": f"NETCONF query skipped: {nc_result['error']}",
                    })

    # ── Step 2b: Auto-remediation for BGP / OSPF / Error Spike (needs discovery) ──
    alert_type = alert.get("type")
    if remediation_result is None and has_ssh and cli_results:
        if alert_type == "BGP Session Down":
            on_stream({"type": "step", "step": 2, "label": "Attempting BGP auto-remediation..."})
            remediation_result = _auto_remediate_bgp(device, cli_results, on_stream)
        elif alert_type == "OSPF Neighbor Flap":
            on_stream({"type": "step", "step": 2, "label": "Attempting OSPF auto-remediation..."})
            remediation_result = _auto_remediate_ospf(device, cli_results, on_stream, alert)
        elif alert_type == "Interface Errors":
            on_stream({"type": "step", "step": 2, "label": "Attempting interface error remediation..."})
            remediation_result = _auto_remediate_error_interface(device, cli_results, on_stream)
        elif alert_type in _PROTO_FOR_ALERT:
            on_stream({"type": "step", "step": 2, "label": f"Attempting {_PROTO_FOR_ALERT[alert_type][2]} auto-remediation..."})
            remediation_result = _auto_remediate_protocol(device, alert, on_stream)
        elif alert_type in (protocols.T_ROUTES, protocols.T_ROUTEMISS):
            on_stream({"type": "step", "step": 2, "label": "Re-checking the route table..."})
            remediation_result = _auto_check_routes(device, alert, on_stream)

    # ── Step 3: Build AI prompt ────────────────────────────────────────────────
    on_stream({"type": "step", "step": 3, "label": "Running AI root cause analysis..."})

    cli_section = (
        "\n\n".join(
            f"```\n{device['name']}# {r['command']}\n{r['output'] or r.get('error','(no output)')}\n```"
            for r in cli_results
        ) if cli_results
        else "(No CLI output — SSH failed)"
    )

    remediation_summary = ""
    if remediation_result:
        status_str = "SUCCESSFUL" if remediation_result["success"] else "ATTEMPTED (result unclear)"
        cmds_str   = "\n".join(
            f"  {c['command']}  →  {'OK' if c['status'] == 'ok' else 'ERROR: ' + c['output'][:60]}"
            for c in remediation_result["commands"]
        )
        remediation_summary = f"""
AUTO-REMEDIATION {status_str}:
Commands executed:
{cmds_str}

Interface state after fix:
{remediation_result.get('check_after', '(unknown)')}
"""

    user_prompt = f"""DEVICE INFORMATION:
- Hostname: {device['name']}
- IP: {device['ip']}
- Vendor/OS: {device['vendor']} {device['os_type']}
- Role: {device['role']}

ACTIVE ALERT:
- Severity: {alert['severity']}
- Type: {alert['type']}
- Interface: {alert.get('interface', 'N/A')}
- Description: {alert['description']}
- Triggered: {alert['triggered_at']}
{remediation_summary}
REAL CLI OUTPUT FROM DEVICE:
{cli_section}

Please diagnose this issue following the format in your system instructions.
{"Note: Auto-remediation was already applied above — include its outcome in your analysis." if remediation_result else ""}"""

    # ── Step 4: Stream AI response ─────────────────────────────────────────────
    full_response = ""
    try:
        if not os.getenv("GROQ_API_KEY"):
            # No LLM configured: fall back to the built-in rule-based analysis
            # instead of showing a red "AI analysis failed" error.
            from services import advice
            full_response = advice.offline_report(device, alert)
            on_stream({"type": "ai_token", "text": full_response})
            raise StopIteration
        stream = get_client().chat.completions.create(
            model=MODEL,
            max_tokens=2000,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": user_prompt},
            ],
            stream=True,
        )
        for chunk in stream:
            text = chunk.choices[0].delta.content or ""
            if text:
                full_response += text
                on_stream({"type": "ai_token", "text": text})
    except StopIteration:
        pass
    except Exception as e:
        full_response = f"AI analysis failed: {e}"
        on_stream({"type": "ai_token", "text": full_response})

    # ── Step 5: Extract RCA / confidence ──────────────────────────────────────
    conf_match = re.search(r"\*\*Confidence:\*\*\s*(\d+)%", full_response, re.IGNORECASE)
    confidence = int(conf_match.group(1)) if conf_match else 80

    rca_match = re.search(r"\*\*Root Cause:\*\*\s*(.+)", full_response, re.IGNORECASE)
    rca       = rca_match.group(1).strip() if rca_match else alert["description"]

    rem_section = (
        full_response.split("## 🔧 REMEDIATION")[-1]
        if "## 🔧 REMEDIATION" in full_response else ""
    )
    fix_blocks = re.findall(r"```[^\n]*\n([\s\S]*?)```", rem_section)
    fix_blocks = [b for b in fix_blocks if _looks_like_real_cli(b)]

    # Build two separate fix_block lists:
    #   ticket_fix_blocks — commands actually executed (shown in ticket FIX APPLIED)
    #   apply_blocks      — clean config-only AI commands for the Apply button
    #                       (only shown when auto-remediation failed/skipped)
    SHOW_PREFIXES = ("show ", "ping ", "traceroute ", "debug ", "!", "---")
    device_prompt = device["name"].lower()

    apply_blocks = []
    for block in fix_blocks:
        config_lines = [
            line for line in block.splitlines()
            if line.strip()
            and not line.strip().lower().startswith(SHOW_PREFIXES)
            and not line.strip().lower().startswith(device_prompt)
        ]
        if config_lines:
            apply_blocks.append("\n".join(config_lines))

    # For the ticket FIX APPLIED field: show what was actually run on the device
    if remediation_result and remediation_result["commands"]:
        executed_block = "\n".join(
            c["command"] + ("  # ERROR" if c["status"] != "ok" else "")
            for c in remediation_result["commands"]
        )
        ticket_fix_blocks = [executed_block]
    else:
        ticket_fix_blocks = apply_blocks

    auto_remediated = bool(remediation_result and remediation_result["success"])

    # ── Step 6: Save session ──────────────────────────────────────────────────
    messages = [
        {"role": "user",      "content": user_prompt},
        {"role": "assistant", "content": full_response},
    ]
    store.update_diag_session(session_id, messages, "complete", {
        "rca": rca, "confidence": confidence, "fix_blocks": ticket_fix_blocks,
    })
    store.update_alert_status(alert["id"], "rca")

    # ── Attach before/after metrics to the ticket ──────────────────────────
    # iface comes from Link Down alerts; for others we use a synthetic key
    _iface_key = alert.get("interface") or alert.get("type", "device").replace(" ", "_").lower()
    store.attach_metrics_to_ticket(
        ticket_id=session_id,
        device_id=device["id"],
        iface=_iface_key,
        alert_triggered_at=alert.get("triggered_at", ""),
        metric_name="error_rate",
    )
    if auto_remediated:
        store.update_ticket_after_metrics(session_id)

    on_stream({
        "type":       "complete",
        "sessionId":  session_id,
        "rca":        rca,
        "confidence": confidence,
        # Auto-remediation succeeded → show executed commands (display only, no Apply button)
        # Auto-remediation failed/skipped → show clean AI commands + Apply button
        "fixBlocks":  ticket_fix_blocks if auto_remediated else apply_blocks,
        "remediated": auto_remediated,
    })

    return {
        "session_id":   session_id,
        "rca":          rca,
        "confidence":   confidence,
        "fix_blocks":   ticket_fix_blocks,
        "full_response":full_response,
        "messages":     messages,
        "remediated":   auto_remediated,
    }


# ── Follow-up chat ─────────────────────────────────────────────────────────────

def continue_chat(session_id: str, user_message: str, on_stream):
    session  = store.get_diag_session(session_id)
    messages = list(session["messages"]) if session else []

    openai_messages = [
        {"role": "system", "content": SYSTEM_PROMPT + "\n\nYou are in a follow-up conversation. Be concise and technical."}
    ] + [m for m in messages if m["role"] in ("user", "assistant")]
    openai_messages.append({"role": "user", "content": user_message})

    full_response = ""
    stream = get_client().chat.completions.create(
        model=MODEL, max_tokens=1000, messages=openai_messages, stream=True,
    )
    for chunk in stream:
        text = chunk.choices[0].delta.content or ""
        if text:
            full_response += text
            on_stream({"type": "ai_token", "text": text})

    messages.append({"role": "user",      "content": user_message})
    messages.append({"role": "assistant", "content": full_response})

    if session:
        store.update_diag_session(session_id, messages, "complete", session.get("result"))

    on_stream({"type": "complete"})
    return full_response