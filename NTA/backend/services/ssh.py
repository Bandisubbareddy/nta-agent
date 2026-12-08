"""
SSH Service — connects to real Cisco/Juniper devices via Netmiko.
Connection pool keeps sessions alive between requests.
"""
import threading
import time
import os
from netmiko import ConnectHandler, NetmikoTimeoutException, NetmikoAuthenticationException

# Thread-safe connection pool
_pool: dict = {}
_pool_lock = threading.Lock()

SSH_TIMEOUT = int(os.getenv("SSH_TIMEOUT", "15"))
# Slow lab/virtual devices (cEOS, vMX, XRv ...) can need 5-10 s just to log in, and a busy one
# answers a show command slowly. These are the limits Netmiko/Paramiko apply while connecting
# and reading; raise them in .env if you still see "Error reading SSH protocol banner".
SSH_CONN_TIMEOUT = int(os.getenv("SSH_CONN_TIMEOUT", "30"))
SSH_BANNER_TIMEOUT = int(os.getenv("SSH_BANNER_TIMEOUT", "30"))
SSH_AUTH_TIMEOUT = int(os.getenv("SSH_AUTH_TIMEOUT", "30"))
SSH_READ_TIMEOUT = int(os.getenv("SSH_READ_TIMEOUT", "30"))
SSH_CONNECT_RETRIES = max(1, int(os.getenv("SSH_CONNECT_RETRIES", "2")))
# After a failed login, further callers fail fast for this many seconds instead of each one
# queueing up behind the device lock and waiting out its own full connect timeout (that pile-up
# is what made a whole poll cycle overrun and get skipped).
SSH_FAIL_COOLDOWN = int(os.getenv("SSH_FAIL_COOLDOWN", "15"))
_fail_until: dict = {}          # device id -> (monotonic time until which we fail fast, last error text)


NETMIKO_DEVICE_TYPE_MAP = {
    "cisco_xr":      "cisco_xr",
    "cisco_ios":     "cisco_ios",
    "cisco_xe":      "cisco_xe",
    "cisco_nxos":    "cisco_nxos",
    "junos":         "juniper_junos",
    "juniper":       "juniper_junos",
    "juniper_junos": "juniper_junos",
    "arista_eos":    "arista_eos",
    "arista":        "arista_eos",
    "nokia_srl":     "nokia_srl",
    "nokia":         "nokia_srl",
}

# One lock per device: a Netmiko session is a single SSH channel and is NOT
# safe to use from several threads at once. The poller, health checks,
# topology, hardware and drift jobs all share the pooled connection, and
# interleaved reads/writes on it is what produces "Socket is closed".
_dev_locks: dict = {}
_dev_locks_guard = threading.Lock()


def _device_lock(dev_id: str) -> threading.RLock:
    with _dev_locks_guard:
        lock = _dev_locks.get(dev_id)
        if lock is None:
            lock = _dev_locks[dev_id] = threading.RLock()
        return lock


def _build_netmiko_params(device: dict) -> dict:
    dt = NETMIKO_DEVICE_TYPE_MAP.get(device.get("device_type", "cisco_ios"), "cisco_ios")
    return {
        "device_type":    dt,
        "host":           device["ip"],
        "username":       device.get("ssh_user") or device.get("username", ""),
        "password":       device.get("ssh_pass") or device.get("password", ""),
        "port":           device.get("ssh_port") or device.get("port", 22),
        "timeout":        SSH_TIMEOUT,
        "conn_timeout":   SSH_CONN_TIMEOUT,
        "banner_timeout": SSH_BANNER_TIMEOUT,
        "auth_timeout":   SSH_AUTH_TIMEOUT,
        "session_timeout": SSH_TIMEOUT * 2,
        "keepalive":      30,                 # stops idle sessions being dropped between polls
        "fast_cli":       False,
        "global_delay_factor": 1,
    }


def get_connection(device: dict):
    """Get or create a pooled Netmiko connection.

    Runs under the per-device lock (re-entrant, so callers that already hold it are fine) and
    connects WITHOUT holding the global pool lock, so one slow device can no longer stall the
    connection lookups of every other device."""
    dev_id = device["id"]
    with _device_lock(dev_id):
        with _pool_lock:
            conn = _pool.get(dev_id)
        if conn is not None:
            try:
                if conn.is_alive():
                    return conn
            except Exception:
                pass
            _drop(dev_id, conn)

        until, why = _fail_until.get(dev_id, (0, ""))
        if time.monotonic() < until:
            raise ConnectionError(f"SSH to {device['name']} failed a moment ago ({why}); retrying shortly")

        params = _build_netmiko_params(device)
        print(f"[SSH] Connecting to {device['name']} ({device['ip']}) as {params['username']}")
        last = None
        for attempt in range(1, SSH_CONNECT_RETRIES + 1):
            try:
                conn = ConnectHandler(**params)
                break
            except NetmikoAuthenticationException:
                _fail_until[dev_id] = (time.monotonic() + SSH_FAIL_COOLDOWN, "authentication failed")
                raise                                   # wrong password: retrying only risks a lockout
            except Exception as e:                      # banner/timeout/socket errors are often transient
                last = e
                if attempt < SSH_CONNECT_RETRIES:
                    time.sleep(1.5)
        else:
            _fail_until[dev_id] = (time.monotonic() + SSH_FAIL_COOLDOWN, str(last).splitlines()[0][:80])
            raise last
        _fail_until.pop(dev_id, None)
        with _pool_lock:
            _pool[dev_id] = conn
        print(f"[SSH] Connected: {device['name']}")
        return conn


def _drop(dev_id: str, conn):
    with _pool_lock:
        if _pool.get(dev_id) is conn:
            del _pool[dev_id]
    try:
        conn.disconnect()
    except Exception:
        pass


def disconnect(device_id: str):
    """Close the pooled session. Waits for a command that is running on it (closing the socket
    under it is what caused 'WinError 10038 ... not a socket')."""
    with _device_lock(device_id):
        _fail_until.pop(device_id, None)
        with _pool_lock:
            conn = _pool.pop(device_id, None)
        if conn:
            try:
                conn.disconnect()
            except Exception:
                pass


def disconnect_all():
    with _pool_lock:
        for dev_id, conn in list(_pool.items()):
            try:
                conn.disconnect()
            except Exception:
                pass
        _pool.clear()


def _is_stale_connection_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(s in msg for s in (
        "socket is closed",
        "connection closed",
        "channel closed",
        "not active",
        "eof",
        "broken pipe",
        "pattern not detected",
        "search pattern",
        "read timed out",
    ))


def run_command(device: dict, command: str) -> str:
    """Run a single show command and return output string.

    Serialised per device (see _device_lock). If the pooled connection has
    gone stale (e.g. 'Socket is closed' after an idle timeout on the device
    side), evict it and retry once on a fresh connection before raising.
    """
    dev_id = device["id"]
    with _device_lock(dev_id):
        conn = get_connection(device)
        try:
            output = conn.send_command(command, read_timeout=SSH_READ_TIMEOUT)
            if not output or not output.strip():
                # Some platforms (esp. IOS-XR) return empty output if the
                # session prompt is out of sync. Re-sync and retry once.
                conn.send_command("\n", read_timeout=5, expect_string=r"[#>]")
                output = conn.send_command(command, read_timeout=SSH_READ_TIMEOUT)
            return output
        except Exception as e:
            if _is_stale_connection_error(e):
                disconnect(dev_id)
                conn = get_connection(device)
                return conn.send_command(command, read_timeout=SSH_READ_TIMEOUT)
            raise


def run_command_fresh(device: dict, command: str, read_timeout: int = None) -> str:
    """Run one command on a brand-new, short-lived session (not the pool).

    Used for big/slow outputs such as the full running-config, so they can't
    be corrupted by (or corrupt) the shared pooled session.
    """
    params = _build_netmiko_params(device)
    with ConnectHandler(**params) as conn:
        return conn.send_command(command, read_timeout=read_timeout or SSH_TIMEOUT * 4)


def run_commands(device: dict, commands: list, on_progress=None) -> list:
    """Run multiple commands sequentially. Calls on_progress(result) per command."""
    results = []
    dev_id = device["id"]
    with _device_lock(dev_id):
        conn = get_connection(device)

        for cmd in commands:
            try:
                try:
                    output = conn.send_command(cmd, read_timeout=SSH_TIMEOUT)
                except Exception as e:
                    if _is_stale_connection_error(e):
                        disconnect(dev_id)
                        conn = get_connection(device)
                        output = conn.send_command(cmd, read_timeout=SSH_TIMEOUT)
                    else:
                        raise
                result = {"command": cmd, "output": output, "error": None}
            except Exception as e:
                result = {"command": cmd, "output": "", "error": str(e)}

            results.append(result)
            if on_progress:
                on_progress(result)

    return results


def test_connection(device: dict) -> dict:
    """Ping + SSH test. Returns dict with reachable/sshOk/error/latency."""
    result = {"reachable": False, "sshOk": False, "error": None, "latency": None}

    # ICMP ping — shell out to the system `ping` binary instead of using
    # ping3's raw socket, since raw ICMP sockets require root/CAP_NET_RAW
    # and silently fail under a normal user even when the host is reachable.
    try:
        import platform
        import subprocess
        import time as _time

        is_windows = platform.system().lower() == "windows"
        count_flag = "-n" if is_windows else "-c"
        timeout_flag = "-w" if is_windows else "-W"
        timeout_val = "2000" if is_windows else "2"  # ms on Windows, seconds elsewhere

        cmd = ["ping", count_flag, "1", timeout_flag, timeout_val, device["ip"]]

        start = _time.monotonic()
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        elapsed_ms = round((_time.monotonic() - start) * 1000, 2)

        result["reachable"] = proc.returncode == 0
        result["latency"] = elapsed_ms if result["reachable"] else None
        if not result["reachable"]:
            result["error"] = "Ping failed: no reply (ICMP unreachable or blocked)"
    except subprocess.TimeoutExpired:
        result["reachable"] = False
        result["error"] = "Ping failed: timed out"
    except Exception as e:
        result["reachable"] = False
        result["error"] = f"Ping failed: {e}"

    if not result["reachable"]:
        return result

    # SSH check
    try:
        conn = get_connection(device)
        result["sshOk"] = True
    except NetmikoAuthenticationException as e:
        result["sshOk"] = False
        result["error"] = f"Auth failed: {e}"
    except NetmikoTimeoutException as e:
        result["sshOk"] = False
        result["error"] = f"SSH timeout: {e}"
    except Exception as e:
        result["sshOk"] = False
        result["error"] = f"SSH error: {e}"

    return result


def save_config(conn, device_type: str) -> str:
    """Persist the running config in a way that cannot hang on a confirm prompt.

    `copy running-config startup-config` asks "Destination filename [startup-config]?"
    on IOS/EOS and may ask [confirm]; send_command() waits for the normal prompt and
    times out ("Pattern not detected"), so the config looked saved but was not.
    send_command_timing + an explicit Enter handles both the prompting and the
    silent platforms. Commit-based platforms (JunOS / IOS-XR) are already saved."""
    dt = (device_type or "").lower()
    if "junos" in dt or "juniper" in dt or "xr" in dt:
        return "(committed — nothing more to save)"
    cmd = "copy running-config startup-config" if "nxos" in dt else "write memory"
    out = last = conn.send_command_timing(cmd, read_timeout=30)
    for _ in range(3):
        low = last.lower()                       # look only at the newest reply
        if "destination filename" in low or "[confirm]" in low:
            last = conn.send_command_timing("\n", read_timeout=30)
        elif "(y/n)" in low or "[y/n]" in low:
            last = conn.send_command_timing("y", read_timeout=30)
        else:
            break
        out += "\n" + last
    return out


def apply_remediation(device: dict, commands: list) -> str:
    """Apply config commands to a device. Handles IOS/NX-OS/JunOS config mode."""
    with _device_lock(device["id"]):
        return _apply_remediation_locked(device, commands)


def _apply_remediation_locked(device: dict, commands: list) -> str:
    conn = get_connection(device)
    dt = device.get("device_type", "cisco_ios")

    try:
        if "junos" in dt or "juniper" in dt:
            config_cmds = commands + ["commit and-quit"]
            output = conn.send_config_set(config_cmds)
        elif "xr" in dt:
            # IOS-XR: candidate config requires an explicit "commit"
            config_cmds = [c for c in commands if c.strip().lower() not in ("end", "write memory", "wr mem")]
            if "commit" not in [c.strip().lower() for c in config_cmds]:
                config_cmds = config_cmds + ["commit"]
            output = conn.send_config_set(config_cmds)
        else:
            # Strip any save command the AI put in the list — saving is done once, safely, below
            cfg = [c for c in commands if c.strip().lower() not in
                   ("write memory", "wr mem", "wr", "copy running-config startup-config", "copy run start")]
            output = conn.send_config_set(cfg)
            try:
                output += "\n" + save_config(conn, dt)
            except Exception as e:
                output += f"\n[WARN] configuration applied but NOT saved to startup: {e}"

        return output
    finally:
        # Config-mode transitions (esp. IOS-XR: global config -> interface
        # config -> commit -> exit) can leave the pooled session's read
        # buffer out of sync with the device's actual prompt/mode. Any
        # command sent afterward on the same pooled connection (e.g. from
        # the manual command console) can then get concatenated with
        # leftover buffered output, producing spurious "Invalid input
        # detected" errors even though the remediation itself succeeded.
        # Evict the connection here so the very next command opens a
        # clean, freshly-synced session.
        disconnect(device["id"])


def get_diag_commands(device: dict, issue_type: str) -> list:
    """Return the right show commands for a given issue type and OS."""
    dt = device.get("device_type", "cisco_ios")
    is_junos = "junos" in dt or "juniper" in dt
    is_nxos  = "nxos" in dt
    is_xr    = "xr" in dt

    sets = {
        "Link Down": {
            "junos": [
                "show interfaces terse",
                "show interfaces detail | match 'Physical|error|input|output'",
                "show lldp neighbors",
                "show log | last 50",
            ],
            "nxos": [
                "terminal length 0",
                "show interface status",
                "show interface counters errors",
                "show cdp neighbors detail",
                "show logging last 50",
            ],
            "ios": [
                "terminal length 0",
                "show ip interface brief",
                "show interfaces | include line|error|CRC|reset",
                "show lldp neighbors detail",
                "show logging | last 50",
            ],
            "xr": [
                "terminal length 0",
                "show ipv4 interface brief",
                "show interfaces brief",
                "show lldp neighbors detail",
                "show logging last 50",
            ],
        },
        "BGP Session Down": {
            "junos": [
                "show bgp summary",
                "show bgp neighbor",
                "show route protocol bgp summary",
                "show log | match BGP | last 30",
            ],
            "nxos": [
                "terminal length 0",
                "show bgp vrf all summary",
                "show bgp vrf all neighbors",
                "show ip route bgp",
                "show logging | include BGP | last 30",
            ],
            "ios": [
                "terminal length 0",
                "show bgp summary",
                "show bgp neighbors",
                "show ip route bgp",
                "show logging | include BGP | last 30",
            ],
            "xr": [
                "terminal length 0",
                "show bgp ipv4 unicast summary",
                "show bgp neighbors",
                "show route bgp",
                "show logging last 30",
            ],
        },
        "OSPF Neighbor Flap": {
            "junos": [
                "show ospf neighbor",
                "show ospf interface",
                "show log | match OSPF | last 30",
            ],
            "nxos": [
                "terminal length 0",
                "show ip ospf neighbor",
                "show ip ospf interface",
                "show logging | include OSPF | last 30",
            ],
            "ios": [
                "terminal length 0",
                "show ip ospf neighbor",
                "show ip ospf interface brief",
                "show logging | include OSPF | last 30",
            ],
            "xr": [
                "terminal length 0",
                "show ospf neighbor",
                "show ospf interface brief",
                "show logging last 30",
            ],
            # Nokia SR Linux (verify syntax on your SR Linux release)
            "srl": [
                "show network-instance default protocols ospf neighbor",
                "show network-instance default protocols ospf interface",
            ],
        },
        "Interface Errors": {
            "junos": [
                "show interfaces detail | match 'error|drop|Physical'",
                "show pfe statistics traffic",
                "show log | last 30",
            ],
            "nxos": [
                "terminal length 0",
                "show interface counters errors",
                "show interface counters",
                "show logging last 30",
            ],
            "ios": [
                "terminal length 0",
                "show interfaces counters errors",
                "show policy-map interface",
                "show logging | last 30",
            ],
            "xr": [
                "terminal length 0",
                "show interfaces accounting",
                "show policy-map interface all",
                "show logging last 30",
            ],
        },
        "Packet Loss": {
            "junos": [
                "show interfaces detail | match 'drop|queue|Physical'",
                "show pfe statistics traffic",
                "show class-of-service interface",
            ],
            "nxos": [
                "terminal length 0",
                "show interface counters errors",
                "show policy-map interface",
                "show processes cpu | head 20",
            ],
            "ios": [
                "terminal length 0",
                "show interfaces counters errors",
                "show policy-map interface",
                "show processes cpu | head 20",
            ],
        },
        "High Latency": {
            "junos": [
                "show interfaces detail | match 'drop|queue|Physical'",
                "show class-of-service interface",
                "show system processes extensive | match 'CPU|Mem' | last 20",
            ],
            "nxos": [
                "terminal length 0",
                "show policy-map interface",
                "show processes cpu | head 20",
                "show interface counters errors",
            ],
            "ios": [
                "terminal length 0",
                "show policy-map interface",
                "show processes cpu sorted | head 20",
                "show interfaces counters errors",
            ],
            "xr": [
                "terminal length 0",
                "show policy-map interface all",
                "show processes cpu | head 20",
                "show interfaces accounting",
            ],
        },
        "High CPU Utilization": {
            "junos": [
                "show system processes extensive | last 30",
                "show chassis routing-engine",
            ],
            "nxos": [
                "terminal length 0",
                "show processes cpu sort",
                "show system resources",
            ],
            "ios": [
                "terminal length 0",
                "show processes cpu sorted | head 30",
                "show processes cpu history",
            ],
            "xr": [
                "terminal length 0",
                "show processes cpu | head 30",
            ],
        },
        "High Memory Utilization": {
            "junos": [
                "show system memory",
                "show system processes extensive | match Mem | last 30",
            ],
            "nxos": [
                "terminal length 0",
                "show system resources",
                "show processes memory sort",
            ],
            "ios": [
                "terminal length 0",
                "show processes memory sorted | head 30",
                "show memory statistics",
            ],
            "xr": [
                "terminal length 0",
                "show processes memory | head 30",
            ],
        },
        "High Bandwidth Utilization": {
            "junos": [
                "show interfaces detail | match 'Physical|bps|utiliz'",
                "show interfaces statistics",
            ],
            "nxos": [
                "terminal length 0",
                "show interface counters rate",
                "show interface status",
            ],
            "ios": [
                "terminal length 0",
                "show interfaces | include line|rate|duplex",
                "show interfaces summary",
            ],
            "xr": [
                "terminal length 0",
                "show interfaces brief",
                "show interfaces accounting",
            ],
        },
        "Environmental Alarm": {
            "junos": [
                "show chassis environment",
                "show chassis alarms",
                "show log | match 'temp|fan|power' | last 30",
            ],
            "nxos": [
                "terminal length 0",
                "show environment",
                "show logging | include -i 'temp|fan|power' | last 30",
            ],
            "ios": [
                "terminal length 0",
                "show environment all",
                "show logging | include -i temp|fan|power",
            ],
            "xr": [
                "terminal length 0",
                "show environment all",
                "show logging last 30",
            ],
        },
        "Device Unreachable": {
            "junos": ["show system uptime"],
            "nxos": ["show system uptime"],
            "ios": ["show version | include uptime"],
            "xr": ["show version | include uptime"],
        },
        "SSH Unreachable": {
            "junos": ["show system uptime"],
            "nxos": ["show system uptime"],
            "ios": ["show version | include uptime"],
            "xr": ["show version | include uptime"],
        },
        "Config Drift": {
            "junos": [
                "show configuration | compare rollback 1",
                "show system commit",
            ],
            "nxos": [
                "terminal length 0",
                "show running-config diff",
                "show accounting log | last 30",
            ],
            "ios": [
                "terminal length 0",
                "show archive config differences",
                "show archive log config all | last 30",
            ],
            "xr": [
                "terminal length 0",
                "show configuration commit changes last 1",
            ],
        },
        "Security Event": {
            "junos": ["show log | match 'auth|denied' | last 30"],
            "nxos": ["terminal length 0", "show logging | include -i 'auth|denied' | last 30"],
            "ios": ["terminal length 0", "show logging | include -i auth|denied"],
            "xr": ["terminal length 0", "show logging last 30"],
        },
        "gNMI Telemetry Unavailable": {
            "junos": ["show system connections | match 57400", "show configuration system services"],
            "nxos": ["terminal length 0", "show running-config | include grpc|gnmi"],
            "ios": ["terminal length 0", "show running-config | include gnmi"],
            "xr": ["terminal length 0", "show grpc status"],
        },
    }

    from services.protocols import DIAG_SETS      # IS-IS / LDP / BFD / routes / flaps / blind-spot
    sets.update(DIAG_SETS)
    fallback = sets.get(issue_type, sets["Link Down"])
    if is_junos:
        os_key = "junos"
    elif is_nxos:
        os_key = "nxos"
    elif is_xr:
        os_key = "xr"
    elif "srl" in dt or "nokia" in dt:
        os_key = "srl"
    else:
        os_key = "ios"
    return fallback.get(os_key, fallback.get("ios", []))

def os_family(device: dict) -> str:
    """Normalised platform family used by the OSPF config builders and diagnostics:
    'ios' | 'nxos' | 'xr' | 'eos' | 'junos' | 'srl'."""
    dt = str(device.get("device_type") or "cisco_ios").lower()
    if "junos" in dt or "juniper" in dt:
        return "junos"
    if "nxos" in dt:
        return "nxos"
    if "xr" in dt:
        return "xr"
    if "eos" in dt or "arista" in dt:
        return "eos"
    if "srl" in dt or "nokia" in dt:
        return "srl"
    return "ios"


def get_ospf_neighbor_command(device: dict) -> str:
    """The 'show OSPF neighbors' command for this device's platform."""
    for cmd in get_diag_commands(device, "OSPF Neighbor Flap"):
        if "ospf neighbor" in cmd.lower():
            return cmd
    return "show ip ospf neighbor"
