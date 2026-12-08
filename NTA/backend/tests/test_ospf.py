"""Run: cd backend && python -m pytest tests -q   (or: python tests/test_ospf.py)"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DEVICES_YAML", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "devices.yaml"))
from unittest import mock
import pytest

import store
from services import ospf_config as oc
from services.ssh import os_family, get_diag_commands, get_ospf_neighbor_command

XR = """Neighbor ID     Pri   State           Dead Time   Address         Interface
10.0.0.2        1     FULL/  -        00:00:33    10.1.1.2        GigabitEthernet0/0/0/1
10.0.0.3        1     INIT/  -        00:00:35    10.1.2.2        GigabitEthernet0/0/0/2
"""
JUNOS = """Address          Interface              State           ID               Pri  Dead
10.1.1.2         ge-0/0/0.0             Full            10.0.0.2           128    33
10.1.2.2         ge-0/0/1.0             Init            10.0.0.3           128    35
"""
EOS = """Neighbor ID     Instance VRF      Pri State                  Dead Time   Address         Interface
10.0.0.2        1        default  1   FULL/DR                00:00:35    10.1.1.2        Ethernet1
10.0.0.3        1        default  1   2-WAY/DROTHER          00:00:31    10.1.2.2        Ethernet2
"""
SRL = """| Neighbor Router-ID | Interface        | State   | Priority |
| 10.0.0.2           | ethernet-1/1.0   | full    | 1        |
| 10.0.0.3           | ethernet-1/2.0   | exstart | 1        |
"""
IOS_OK = "10.0.0.2  1  FULL/DR  00:00:31  10.1.1.2  GigabitEthernet0/1\n"


@pytest.fixture(autouse=True)
def devices():
    store._devices.clear()
    store.load_devices_from_yaml()
    yield


def dev(name):
    return next(d for d in store.get_all_devices() if d["name"] == name)


def test_device_types_fixed():
    assert dev("PE3-Arista")["device_type"] == "arista_eos"
    assert dev("nokia_srl")["device_type"] == "nokia_srl"
    assert dev("PE1-Juniper")["device_type"] == "juniper_junos"
    assert dev("RR1")["device_type"] == "cisco_xr"
    assert [os_family(dev(n)) for n in ("RR1", "PE3-Arista", "nokia_srl", "PE1-Juniper")] == ["xr", "eos", "srl", "junos"]


@pytest.mark.parametrize("out,bad_ip,bad_if", [
    (XR, "10.0.0.3", "GigabitEthernet0/0/0/2"),
    (JUNOS, "10.1.2.2", "ge-0/0/1.0"),
    (EOS, "10.0.0.3", "Ethernet2"),
    (SRL, "10.0.0.3", "ethernet-1/2.0"),
])
def test_parse_each_vendor(out, bad_ip, bad_if):
    nb = oc.parse_ospf_neighbors(out)
    assert len(nb) == 2
    bad = oc.neighbors_not_full(out)
    assert len(bad) == 1 and bad[0]["neighbor_id"] == bad_ip and bad[0]["interface"] == bad_if


def test_all_full_is_clean():
    assert oc.neighbors_not_full(IOS_OK) == []


def test_old_health_alias_no_longer_falls_back_to_link_down():
    assert "ospf" in " ".join(get_diag_commands(dev("RR1"), "OSPF Flap")).lower()
    assert get_ospf_neighbor_command(dev("RR1")) == "show ospf neighbor"


def test_flap_finder_uses_new_parser():
    from services.diagnostics import _find_flapped_ospf_neighbor
    r = _find_flapped_ospf_neighbor([{"command": "show ospf neighbor", "output": JUNOS}])
    assert r["neighbor_id"] == "10.1.2.2" and r["interface"] == "ge-0/0/1.0"


CFG = {"process_id": 1, "router_id": "1.1.1.1", "area": 0,
       "interfaces": [{"name": "Loopback0", "passive": True},
                      {"name": "GigabitEthernet0/0/0/1", "cost": 10, "network_type": "point-to-point"}]}


@pytest.mark.parametrize("name,must", [
    ("RR1", ["router ospf 1", "router-id 1.1.1.1", "area 0", "interface GigabitEthernet0/0/0/1", "cost 10", "network point-to-point", "passive enable", "commit"]),
    ("PE3-Arista", ["router ospf 1", "passive-interface Loopback0", "ip ospf area 0.0.0.0", "ip ospf cost 10"]),
    ("PE1-Juniper", ["set routing-options router-id 1.1.1.1", "set protocols ospf area 0.0.0.0 interface Loopback0 passive", "metric 10", "interface-type p2p"]),
    ("nokia_srl", ["set / network-instance default protocols ospf instance 1 admin-state enable", "router-id 1.1.1.1", "interface-type point-to-point", "passive true"]),
])
def test_builders(name, must):
    cmds = "\n".join(oc.preview(dev(name), CFG)["commands"])
    for m in must:
        assert m in cmds, (name, m, cmds)


@pytest.mark.parametrize("bad", [
    {"interfaces": ["Gi0/0; reload"]},
    {"interfaces": ["Gi0/0\nreload"]},
    {"interfaces": ["Gi0/1"], "router_id": "999.1.1.1"},
    {"interfaces": ["Gi0/1"], "process_id": 0},
    {"interfaces": ["Gi0/1"], "area": "abc"},
    {"interfaces": ["Gi0/1"], "interfaces_x": 1, "process_id": "1;x"},
    {"interfaces": []},
    {"interfaces": ["MgmtEth0/RP0/CPU0/0"]},
    {"interfaces": [{"name": "Gi0/1", "network_type": "evil"}]},
])
def test_validation_rejects(bad):
    with pytest.raises(oc.OspfConfigError):
        oc.validate(bad)


def test_mgmt_allowed_with_force():
    assert oc.validate({"interfaces": ["MgmtEth0/RP0/CPU0/0"]}, force=True)


# ── HTTP API ──────────────────────────────────────────────────────────────────
@pytest.fixture
def client():
    import app as appmod
    return appmod.app.test_client()


def test_unknown_api_route_is_json_not_html(client):
    r = client.get("/api/does-not-exist")
    assert r.status_code == 404 and r.is_json


def test_preview_apply_rollback_flow(client):
    d = dev("RR1")
    base = f"/api/ospf/{d['id']}"
    pv = client.post(base + "/preview", json={"config": CFG}).get_json()
    assert pv["hash"] and pv["commands"]

    assert client.post(base + "/apply", json={"config": CFG, "hash": pv["hash"]}).status_code == 400  # no confirm
    assert client.post(base + "/apply", json={"config": CFG, "hash": "bad", "confirm": True}).status_code == 400

    calls = []
    def fake_run(device, cmd):
        calls.append(cmd)
        return "" if "running-config" in cmd else XR.replace("INIT", "FULL")
    with mock.patch.object(oc, "run_command", fake_run), \
         mock.patch.object(oc, "apply_remediation", lambda dv, c: "ok") as _:
        r = client.post(base + "/apply", json={"config": CFG, "hash": pv["hash"], "confirm": True, "verify_wait": 0})
        assert r.status_code == 200, r.get_json()
        body = r.get_json()
        assert body["status"] == "ok" and calls[0] == pv["backup_command"]
        assert body["rollback_commands"]            # process did not exist -> removable
        assert "no router ospf 1" in body["rollback_commands"][0]

        rb = client.post(base + "/rollback", json={"audit_id": body["audit_id"], "confirm": True})
        assert rb.status_code == 200
        assert client.post(base + "/rollback", json={"audit_id": body["audit_id"], "confirm": True}).status_code == 409
    assert len(client.get("/api/ospf/audit").get_json()) == 2


def test_apply_reports_cli_errors(client):
    d = dev("RR1"); base = f"/api/ospf/{d['id']}"
    pv = client.post(base + "/preview", json={"config": CFG}).get_json()
    with mock.patch.object(oc, "run_command", lambda dv, c: ""), \
         mock.patch.object(oc, "apply_remediation", lambda dv, c: "% Invalid input detected at '^' marker."):
        r = client.post(base + "/apply", json={"config": CFG, "hash": pv["hash"], "confirm": True, "verify_wait": 0})
    assert r.status_code == 422 and r.get_json()["status"] == "failed"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
