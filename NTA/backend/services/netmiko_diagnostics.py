"""
Runs read-only troubleshooting commands over SSH via Netmiko whenever
a ticket needs diagnosis (auto-triggered after ticket creation, or
manually from the dashboard's "Run Diagnostics" button).
"""
import logging
from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoTimeoutException, NetmikoAuthenticationException

log = logging.getLogger("nta.netmiko")

# Read-only commands per interface issue. Extend as needed.
DIAGNOSTIC_COMMANDS = {
    "cisco_ios": [
        "show interfaces {interface}",
        "show interfaces {interface} status",
        "show logging | include {interface}",
    ],
    "juniper_junos": [
        "show interfaces {interface} terse",
        "show interfaces {interface} extensive",
        "show log messages | match {interface}",
    ],
}


def run_diagnostics(device, interface):
    """
    device: models.Device
    interface: interface name string, e.g. "GigabitEthernet0/1"
    Returns a text block combining the output of every diagnostic
    command, or an error message if the device could not be reached.
    """
    commands = DIAGNOSTIC_COMMANDS.get(device.vendor, DIAGNOSTIC_COMMANDS["cisco_ios"])

    connection_params = {
        "device_type": device.vendor,
        "host": device.ip,
        "username": device.ssh_username,
        "password": device.ssh_password,
        "port": device.ssh_port or 22,
        "timeout": 10,
    }

    output_blocks = []
    try:
        with ConnectHandler(**connection_params) as conn:
            for cmd_template in commands:
                cmd = cmd_template.format(interface=interface)
                try:
                    result = conn.send_command(cmd, read_timeout=15)
                except Exception as exc:  # command not supported on this platform, etc.
                    result = f"(command failed: {exc})"
                output_blocks.append(f"$ {cmd}\n{result}\n")
    except NetmikoAuthenticationException:
        return f"AUTH FAILED connecting to {device.name} ({device.ip}). Check credentials."
    except NetmikoTimeoutException:
        return f"TIMEOUT connecting to {device.name} ({device.ip}). Device may be unreachable."
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Netmiko diagnostics failed for %s: %s", device.name, exc)
        return f"ERROR running diagnostics on {device.name}: {exc}"

    return "\n".join(output_blocks)
