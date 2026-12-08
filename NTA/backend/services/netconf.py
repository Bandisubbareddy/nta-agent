"""
NETCONF client — fills the "Show/API/NETCONF" box in the architecture
diagram for devices that have it enabled (`device["netconf_enabled"]`),
which was previously just a stored flag in store.py with nothing actually
using it.

Uses `ncclient` (RFC 6241 NETCONF over SSH). This is genuinely wired in —
`get_device_state()` runs a real <get> RPC — but hasn't been validated
against live gear in this environment; vendors differ in which YANG
models/filters they support (JunOS and IOS-XE both speak NETCONF but with
different native encodings), so treat the default filters below as a
starting point to adjust per platform, same caveat as the SSH command
sets in ssh.py.

Kept as an *additional* data source alongside SSH `show` commands, not a
replacement — `run_diagnostic()` in diagnostics.py can call
`get_device_state()` for a netconf_enabled device and fold the XML into
the CLI context sent to the AI model.
"""
try:
    from ncclient import manager
    from ncclient.operations.errors import TimeoutExpiredError
    _NCCLIENT_AVAILABLE = True
except ImportError:
    _NCCLIENT_AVAILABLE = False

NETCONF_PORT_DEFAULT = 830

# Minimal subtree filters per platform family. NETCONF's actual power is
# pulling structured YANG data (ietf-interfaces, openconfig-bgp, etc.)
# instead of screen-scraping `show` text — start with interfaces/system
# since those are common across implementations, add more filters as
# specific YANG models are confirmed supported on your gear.
_FILTERS = {
    "default": """
        <filter>
          <interfaces xmlns="urn:ietf:params:xml:ns:yang:ietf-interfaces"/>
        </filter>
    """,
}


def is_available() -> bool:
    return _NCCLIENT_AVAILABLE


def get_device_state(device: dict, timeout: int = 15) -> dict:
    """Run a NETCONF <get> against the device's operational interface
    state. Returns {"ok": bool, "xml": str|None, "error": str|None}."""
    if not _NCCLIENT_AVAILABLE:
        return {"ok": False, "xml": None, "error": "ncclient not installed"}
    if not device.get("netconf_enabled"):
        return {"ok": False, "xml": None, "error": "NETCONF not enabled for this device"}

    try:
        with manager.connect(
            host=device["ip"],
            port=device.get("netconf_port", NETCONF_PORT_DEFAULT),
            username=device.get("ssh_user"),
            password=device.get("ssh_pass"),
            hostkey_verify=False,
            timeout=timeout,
            device_params={"name": "default"},
        ) as m:
            reply = m.get(filter=_FILTERS["default"])
            return {"ok": True, "xml": reply.xml, "error": None}
    except TimeoutExpiredError:
        return {"ok": False, "xml": None, "error": "NETCONF session timed out"}
    except Exception as e:
        return {"ok": False, "xml": None, "error": str(e)}
