"""
SNMP Service — reachability and interface-status checks that work
independently of SSH.

Uses SNMPv2c (community string) since that's what `device["snmp_community"]`
/ `device["snmp_port"]` in the data model already assume. Every device
already carries these fields (see store.py), they just weren't used
anywhere until now.

Why this exists:
  SSH can be down for reasons that have nothing to do with the device
  being unreachable (SSH daemon not enabled, wrong port, ACL on the vty
  lines, etc). SNMP is a separate, lighter-weight service that's commonly
  left enabled for monitoring even when SSH/NETCONF are locked down or
  briefly unavailable. Polling it gives us a second, independent signal
  for "is this device actually alive" and "what state are its interfaces
  in", so a device isn't stuck showing DOWN/degraded just because SSH
  itself is misconfigured.
"""
import asyncio

from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
    ObjectType, ObjectIdentity, get_cmd, walk_cmd,
)

SNMP_TIMEOUT = 2   # seconds per request
SNMP_RETRIES = 1

# IF-MIB OIDs (standard on virtually every vendor's SNMP agent)
OID_SYS_UPTIME     = "1.3.6.1.2.1.1.3.0"
OID_IF_DESCR       = "1.3.6.1.2.1.2.2.1.2"
OID_IF_ADMIN_STATUS = "1.3.6.1.2.1.2.2.1.7"
OID_IF_OPER_STATUS  = "1.3.6.1.2.1.2.2.1.8"

# ifAdminStatus / ifOperStatus integer -> label
_STATUS_MAP = {1: "up", 2: "down", 3: "testing"}


def _run(coro):
    """Run an async SNMP call from sync code (Flask routes, poller thread)."""
    return asyncio.run(coro)


async def _sys_uptime(ip: str, community: str, port: int):
    engine = SnmpEngine()
    target = await UdpTransportTarget.create(
        (ip, port), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES
    )
    error_indication, error_status, error_index, var_binds = await get_cmd(
        engine,
        CommunityData(community, mpModel=1),   # mpModel=1 -> SNMPv2c
        target,
        ContextData(),
        ObjectType(ObjectIdentity(OID_SYS_UPTIME)),
    )
    if error_indication:
        return False, None, str(error_indication)
    if error_status:
        return False, None, error_status.prettyPrint()

    for name, val in var_binds:
        return True, int(val), None
    return False, None, "No data returned"


def test_snmp(device: dict) -> dict:
    """
    Quick reachability check via SNMP GET of sysUpTime.
    Returns {"reachable": bool, "uptime_seconds": float|None, "error": str|None}
    """
    ip = device["ip"]
    community = device.get("snmp_community", "public")
    port = device.get("snmp_port", 161)

    try:
        ok, ticks, error = _run(_sys_uptime(ip, community, port))
    except Exception as e:
        return {"reachable": False, "uptime_seconds": None, "error": f"SNMP error: {e}"}

    if not ok:
        return {"reachable": False, "uptime_seconds": None, "error": error}

    # sysUpTime is in hundredths of a second (TimeTicks)
    return {"reachable": True, "uptime_seconds": round(ticks / 100.0, 1), "error": None}


async def _walk_table(ip: str, community: str, port: int, oid: str) -> dict:
    """Walk a table OID, return {index: value} keyed by the final OID sub-index."""
    engine = SnmpEngine()
    target = await UdpTransportTarget.create(
        (ip, port), timeout=SNMP_TIMEOUT, retries=SNMP_RETRIES
    )
    results = {}
    obj = ObjectType(ObjectIdentity(oid))

    async for (error_indication, error_status, error_index, var_binds) in walk_cmd(
        engine,
        CommunityData(community, mpModel=1),
        target,
        ContextData(),
        obj,
    ):
        if error_indication or error_status:
            break
        for name, val in var_binds:
            oid_str = str(name)
            idx = oid_str.rsplit(".", 1)[-1]
            results[idx] = val
    return results


def get_interface_states(device: dict) -> dict | None:
    """
    Walk IF-MIB (ifDescr / ifAdminStatus / ifOperStatus) over SNMP.
    Returns {iface_name: "up"|"down"|"admin-down"}, or None on failure.
    """
    ip = device["ip"]
    community = device.get("snmp_community", "public")
    port = device.get("snmp_port", 161)

    try:
        descr  = _run(_walk_table(ip, community, port, OID_IF_DESCR))
        admin  = _run(_walk_table(ip, community, port, OID_IF_ADMIN_STATUS))
        oper   = _run(_walk_table(ip, community, port, OID_IF_OPER_STATUS))
    except Exception as e:
        print(f"[SNMP] Interface walk failed for {device.get('name')}: {e}")
        return None

    if not descr:
        return None

    states = {}
    for idx, name_val in descr.items():
        iface_name = str(name_val)
        admin_state = _STATUS_MAP.get(int(admin.get(idx, 2)), "down") if idx in admin else None
        oper_state  = _STATUS_MAP.get(int(oper.get(idx, 2)), "down") if idx in oper else None

        if admin_state == "down":
            states[iface_name] = "admin-down"
        elif oper_state == "up":
            states[iface_name] = "up"
        else:
            states[iface_name] = "down"

    return states
