"""
Tests for services/protocols.py + the health/diagnostics wiring.
Run:  python tests_protocols.py
No device, network or real database needed.
"""
import os, sys, tempfile, types
os.environ["ALERT_POLICY_ENABLED"] = "false"   # these tests exercise detection; the policy has its own suite

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["PROTOCOL_MEMORY_FILE"] = os.path.join(tempfile.mkdtemp(), "mem.json")
os.environ["CHECK_FAIL_AFTER"] = "3"

from flask import Flask
import store
from services import protocols as P, correlation, notifier, health, diagnostics

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)
notifier.notify = lambda ev, t: None                      # no email / SMS in tests

CLOCK = [1_000_000.0]
P._now = lambda: CLOCK[0]


def tick(sec):
    CLOCK[0] += sec


def fresh_memory():
    P.memory = P._Memory(os.path.join(tempfile.mkdtemp(), "m.json"))


def mk_device(name="R1", dtype="cisco_ios", **extra):
    d = {"id": f"id-{name}", "name": name, "ip": "10.0.0.1", "device_type": dtype,
         "status": "up", "ssh_user": "u", "ssh_pass": "p", "ssh_port": 22}
    d.update(extra)
    store._devices[d["id"]] = d
    return d


def open_alerts(dev, typ=None):
    return [a for a in store.get_all_alerts() if a["device_id"] == dev["id"]
            and (typ is None or a["type"] == typ)]


class Fake:
    """Programmable device: command -> output (or Exception)."""
    def __init__(self):
        self.out = {}
        self.calls = []

    def __call__(self, device, cmd):
        self.calls.append(cmd)
        v = self.out.get(cmd, "")
        if isinstance(v, Exception):
            raise v
        return v


def run_cycle(dev, fake, cmds_only=None):
    """One routing cycle using the fake device (patches health.run_command)."""
    health.run_command = fake
    health.check_routing(dev)
    return fake


ok_count = 0


def ok(msg):
    global ok_count
    ok_count += 1
    print(f"{ok_count:>2} ok: {msg}")


# ═══ 1. parsers ═══════════════════════════════════════════════════════════════
ISIS_IOS = """Tag null:
System Id      Interface     SNPA                State  Holdtime  Type Protocol
R2             Gi0/1         aabb.cc00.0200      Up     25        L1L2 IS-IS
R3             Gi0/2         aabb.cc00.0300      Init   27        L2   IS-IS
"""
r = P.parse_isis(ISIS_IOS, "ios")
assert r["R2"]["up"] and not r["R3"]["up"] and r["R3"]["iface"] == "Gi0/2", r
ISIS_JUNOS = """IS-IS adjacency database:
Interface             System         L State        Hold (secs) SNPA
ge-0/0/0.0            R2             2  Up                   22
ge-0/0/1.0            R3             2  Down                  0
"""
r = P.parse_isis(ISIS_JUNOS, "junos")
assert r["R2"]["up"] and r["R2"]["iface"] == "ge-0/0/0.0" and not r["R3"]["up"], r
ISIS_NXOS = """IS-IS process: 1 VRF: default
System ID       SNPA            Level  State  Hold Time  Interface
R2              N/A             1      UP     00:00:25   Ethernet1/1
"""
assert P.parse_isis(ISIS_NXOS, "nxos")["R2"]["iface"] == "Ethernet1/1"
ok("IS-IS parsed for IOS, Junos, NX-OS")

LDP_IOS = """    Peer LDP Ident: 10.0.0.2:0; Local LDP Ident 10.0.0.1:0
        TCP connection: 10.0.0.2.646 - 10.0.0.1.31234
        State: Oper; Msgs sent/rcvd: 40/41; Downstream
        Up time: 00:05:12
        LDP discovery sources:
          GigabitEthernet0/1, Src IP addr: 10.1.1.2
    Peer LDP Ident: 10.0.0.3:0; Local LDP Ident 10.0.0.1:0
        State: Nonexistent; Msgs sent/rcvd: 1/1; Downstream
        Up time: 00:00:01
"""
r = P.parse_ldp(LDP_IOS, "ios")
assert r["10.0.0.2"]["up"] and r["10.0.0.2"]["uptime"] == 312 and r["10.0.0.2"]["iface"] == "GigabitEthernet0/1"
assert not r["10.0.0.3"]["up"]
LDP_XR = """Peer               GR NSR Up Time     Discovery   Addresses     Labels
                                         ipv4  ipv6  ipv4  ipv6  ipv4   ipv6
10.0.0.2:0         N  N   00:10:12    1     0     2     0     5      0
"""
r = P.parse_ldp(LDP_XR, "xr")
assert r["10.0.0.2"]["up"] and r["10.0.0.2"]["uptime"] == 612, r
LDP_JUNOS = """Address           State        Connection     Hold time  Adv. Mode
10.0.0.2          Operational  Open                  29  DU
10.0.0.3          Nonexistent  Closed                 0  DU
"""
r = P.parse_ldp(LDP_JUNOS, "junos")
assert r["10.0.0.2"]["up"] and not r["10.0.0.3"]["up"]
ok("LDP parsed for IOS, XR, Junos (incl. up-time)")

BFD_IOS = """IPv4 Sessions
NeighAddr                              LD/RD         RH/RS     State     Int
10.1.1.2                             1/1           Up        Up        Gi0/1
10.1.2.2                             2/0           Down      Down      Gi0/2
"""
r = P.parse_bfd(BFD_IOS, "ios")
assert r["10.1.1.2"]["up"] and r["10.1.1.2"]["iface"] == "Gi0/1" and not r["10.1.2.2"]["up"], r
BFD_JUNOS = """Address           State     Interface       Time     Interval  Multiplier
10.1.1.2          Up        ge-0/0/0.0     0.900     0.300        3
"""
assert P.parse_bfd(BFD_JUNOS, "junos")["10.1.1.2"]["iface"] == "ge-0/0/0.0"
BFD_NXOS = """OurAddr         NeighAddr       LD/RD                 RH/RS     Holdown(mult)  State     Int       Vrf
10.1.1.1        10.1.1.2        1090519041/1090519042 Up        5(3)           Up        Eth1/1    default
"""
assert "10.1.1.2" in P.parse_bfd(BFD_NXOS, "nxos")
ok("BFD parsed for IOS, Junos, NX-OS (NX-OS keyed on the neighbor, not our own address)")

BGP_IOS = """Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd
10.0.0.2        4        65001     100     100        5    0    0 00:00:07        3
10.0.0.3        4        65001       0       0        1    0    0 never    Idle
"""
r = P.parse_bgp_peers(BGP_IOS, "ios")
assert r["10.0.0.2"]["up"] and r["10.0.0.2"]["uptime"] == 7 and not r["10.0.0.3"]["up"], r
BGP_JUNOS = """Groups: 1 Peers: 1 Down peers: 0
Peer                     AS      InPkt     OutPkt    OutQ   Flaps Last Up/Dwn State|#Active/Received/Accepted/Damped...
10.0.0.2              65001        120        118       0       2       5:12 Establ
  inet.0: 3/3/3/0
"""
r = P.parse_bgp_peers(BGP_JUNOS, "junos")
assert r["10.0.0.2"]["changes"] == 2 and r["10.0.0.2"]["up"] and r["10.0.0.2"]["uptime"] == 312, r
ok("BGP peers parsed incl. JunOS flap counter and up/down time")

OSPFD_IOS = """ Neighbor 2.2.2.2, interface address 10.1.1.2
    In the area 0 via interface GigabitEthernet0/1
    Neighbor priority is 1, State is FULL, 6 state changes
    Neighbor is up for 00:00:04
"""
r = P.parse_ospf_detail(OSPFD_IOS, "ios")
assert r["2.2.2.2"] == {"up": True, "state": "full", "iface": "GigabitEthernet0/1", "uptime": 4, "changes": 6}, r
OSPFD_JUNOS = """Address          Interface              State           ID               Pri  Dead
10.1.1.2         ge-0/0/0.0             Full            2.2.2.2          128    33
  Area 0.0.0.0, opt 0x52, DR 10.1.1.2, BDR 0.0.0.0
  Up 00:00:09, adjacent 00:00:09
"""
r = P.parse_ospf_detail(OSPFD_JUNOS, "junos")
assert r["10.1.1.2"]["uptime"] == 9 and r["10.1.1.2"]["iface"] == "ge-0/0/0.0", r
ok("OSPF detail parsed (state-change counter, up-time) for IOS-style and Junos")

OSPF_IF = """Interface    PID   Area            IP Address/Mask    Cost  State Nbrs F/C
Lo0          1     0               1.1.1.1/32         1     LOOP  0/0
Gi0/1        1     0               10.1.1.1/30        1     P2P   0/0
Gi0/2        1     0               10.1.2.1/30        1     P2P   1/1
Gi0/3        1     0               10.1.3.1/24        1     DR    0/0
"""
assert P.parse_ospf_iface_problems(OSPF_IF) == ["Gi0/1"], P.parse_ospf_iface_problems(OSPF_IF)
ok("OSPF 'interface up, zero neighbors' found; loopback and lone-DR LAN ignored")

RS_IOS = """IP routing table name is default (0x0)
Route Source    Networks   Subnets    Replicates  Overhead    Memory (bytes)
connected       0          3          0           288         1000
static          0          0          0           0           0
ospf 1          0          5          0           480         2000
  Intra-area: 5 Inter-area: 0 External-1: 0 External-2: 0
Total           0          8          0           768         3000
"""
r = P.parse_route_summary(RS_IOS, "ios")
assert r["total"] == 8 and r["by_proto"]["ospf"] == 5 and r["by_proto"]["connected"] == 3, r
RS_XR = """Route Source                     Routes     Backup     Deleted     Memory(bytes)
connected                        3          1          0           1000
ospf 1                           5          0          0           2000
Total                            13         1          0           3000
"""
r = P.parse_route_summary(RS_XR, "xr")
assert r["total"] == 13 and r["by_proto"]["ospf"] == 5, r
RS_JUNOS = """Autonomous system number: 65000
Router ID: 10.0.0.1

inet.0: 12 destinations, 14 routes (12 active, 0 holddown, 0 hidden)
              Direct:      3 routes,      3 active
               OSPF:      5 routes,      5 active
                BGP:      6 routes,      4 active
inet6.0: 2 destinations, 2 routes (2 active, 0 holddown, 0 hidden)
"""
r = P.parse_route_summary(RS_JUNOS, "junos")
assert r["total"] == 12 and r["by_proto"]["bgp"] == 4, r
assert P.parse_route_summary("Total number of routes: 21\n", "nxos")["total"] == 21
RS_EOS = """Route Source                    Number Of Routes
-------------------------------------
connected                                   3
ospf                                        5
Total Routes                                8
"""
assert P.parse_route_summary(RS_EOS, "eos")["total"] == 8
ok("route summary parsed for IOS, XR, Junos, NX-OS, EOS")

assert P.parse_duration("00:05:12") == 312 and P.parse_duration("1d02h") == 93600
assert P.parse_duration("3w2d") == 3 * 604800 + 2 * 86400 and P.parse_duration("never") is None
assert P.parse_duration("2d 03:12:44") == 2 * 86400 + 3 * 3600 + 12 * 60 + 44
assert P.route_lookup_command("ios", "10.1.0.0/16; reload") is None        # no command injection
assert P.route_lookup_command("junos", "10.1.0.0/16") == "show route 10.1.0.0/16 exact"
assert P.route_missing("% Network not in table", "ios") and P.route_missing("", "junos")
assert not P.route_missing("Routing entry for 10.1.0.0/16\n  Known via ospf", "ios")
ok("durations, route lookup (injection-safe), missing-route detection")

# ═══ 2. old-parser regressions (Junos false positives, wrong BGP command) ═══════
assert diagnostics._find_down_bgp_peer([{"command": "show bgp summary", "output": BGP_JUNOS}]) is None
assert diagnostics._find_down_bgp_peer([{"command": "show bgp summary", "output": BGP_IOS}]) == "10.0.0.3"
rows = diagnostics._ospf_rows("10.1.1.2  ge-0/0/0.0  Init  2.2.2.2  128  33\n")
assert rows == [("10.1.1.2", "init", "ge-0/0/0.0")], rows       # was 'bounce interface 33'
ok("regression: Junos 'Establ' / 'inet.0:' no longer reported as a down BGP peer; Junos OSPF interface = column 2")

for dt in ("cisco_ios", "cisco_xr", "cisco_nxos", "junos"):
    cmds = health._pick(__import__("services.ssh", fromlist=["x"]).get_diag_commands({"device_type": dt}, "BGP Session Down"), "bgp", "summary")
    assert cmds and "summary" in cmds, (dt, cmds)
ok("regression: BGP check now runs 'show bgp ... summary' (it used to run 'terminal length 0' on IOS/XR/NX-OS)")

# ═══ 3. short flap — no syslog needed ═════════════════════════════════════════
fresh_memory()
dev = mk_device("FLAP1")
cur_up = lambda up: {"2.2.2.2": {"up": True, "state": "full", "iface": "Gi0/1", "uptime": up, "changes": None}}
res = P.evaluate_neighbors(dev, "ospf-flap", cur_up(500)); assert not res.problems
tick(10)
res = P.evaluate_neighbors(dev, "ospf-flap", cur_up(510)); assert not res.problems
tick(10)                                               # flapped 3 s ago, recovered, 'up for 3s'
res = P.evaluate_neighbors(dev, "ospf-flap", cur_up(3))
assert res.problems and "flapped" in res.problems[0], res.problems
tick(10)                                               # clean again, but the flap is HELD
res = P.evaluate_neighbors(dev, "ospf-flap", cur_up(13)); assert res.problems, "flap must be held"
tick(P.FLAP_HOLD_SECONDS + 1)
res = P.evaluate_neighbors(dev, "ospf-flap", cur_up(140)); assert not res.problems
ok("flap shorter than the 10 s check is caught from the neighbor's up-time (no syslog), held 120 s, then released")

def cur_chg(n):
    return {"10.0.0.2": {"up": True, "state": "Establ", "iface": "", "uptime": 900, "changes": n}}
fresh_memory(); dev = mk_device("FLAP2", "junos")
P.evaluate_neighbors(dev, "bgp", cur_chg(2), report_down=False); tick(10)
assert not P.evaluate_neighbors(dev, "bgp", cur_chg(2), report_down=False).problems; tick(10)
res = P.evaluate_neighbors(dev, "bgp", cur_chg(3), report_down=False)
assert res.problems and "1 state change" in res.problems[0]
ok("flap caught from the device's own flap/state-change counter even when up-time looks normal")

# ═══ 4. never-up / lost / persistence across restart ══════════════════════════
fresh_memory(); dev = mk_device("NEV1", expected_neighbors={"isis": ["R9"]})
cur = P.parse_isis(ISIS_IOS, "ios")
res = P.evaluate_neighbors(dev, "isis", {k: v for k, v in cur.items() if k == "R2"}, report_down=True)
assert not res.problems
assert P.never_up_expected(dev, "isis", cur, ["R9"]), "expected neighbor that never appeared must be reported"
assert not P.never_up_expected(dev, "isis", cur, ["R2"])
ok("expected neighbor that was never seen working is reported (devices.yaml expected_neighbors)")

P.memory.save()
path = P.memory.path
P.memory = P._Memory(path)                                       # simulate backend restart
assert "R2" in P.seen_keys(dev["id"], "isis")
res = P.evaluate_neighbors(dev, "isis", {}, report_down=True)    # R2 vanished after the restart
assert any("R2" in p and "no longer present" in p for p in res.problems), res.problems
ok("memory survives a restart: a neighbor that vanishes AFTER the restart is still reported lost")

# ═══ 5. route table ═══════════════════════════════════════════════════════════
fresh_memory(); dev = mk_device("RT1", "cisco_xr")
cur = lambda tot, ospf: {"total": tot, "by_proto": {"ospf": ospf, "connected": 3}}
for _ in range(3):
    assert P.evaluate_routes(dev, cur(100, 50))[0] is None
assert P.memory.dev(dev["id"])["routes"]["baseline"]["total"] == 100
text, sev = P.evaluate_routes(dev, cur(80, 30)); assert text and sev == "P2", (text, sev)
text, sev = P.evaluate_routes(dev, cur(60, 0)); assert "ospf routes dropped from 50 to 0" in text and sev == "P1"
text, sev = P.evaluate_routes(dev, cur(140, 50)); assert "grew" in text and sev == "P3"
assert P.evaluate_routes(dev, cur(102, 51))[0] is None                  # inside tolerance
P.accept_route_baseline(dev["id"], cur(140, 50))
assert P.evaluate_routes(dev, cur(140, 50))[0] is None
ok("route count: learns normal, flags drop/growth/protocol-vanished with severity, accept-baseline works")

# ═══ 6. full cycle through health.check_routing + alert lifecycle ═════════════
fresh_memory(); store._alerts.clear(); store._tickets.clear(); store._health_state.clear()
dev = mk_device("CYC1", "cisco_ios", expected_neighbors={"ldp": ["10.9.9.9"], "ospf": ["5.5.5.5"]}, expected_routes=["10.1.0.0/16"])
f = Fake()
f.out.update({
    "show bgp summary": BGP_IOS.replace("10.0.0.3        4        65001       0       0        1    0    0 never    Idle\n", ""),
    "show ip ospf neighbor": "2.2.2.2  1  FULL/DR  00:00:35  10.1.1.2  Gi0/1\n",
    "show lldp neighbors detail": "",
    "show clns neighbors": ISIS_IOS,
    "show mpls ldp neighbor": LDP_IOS,
    "show bfd neighbors": BFD_IOS,
    "show ip ospf neighbor detail": OSPFD_IOS,
    "show ip ospf interface brief": OSPF_IF,
    "show ip route summary": RS_IOS,
    "show ip route 10.1.0.0/16": "% Network not in table",
    "show clock": "*10:00:00.000 UTC Tue Oct 6 2026",
})
f.out["show ip ospf neighbor detail"] = OSPFD_IOS.replace("00:00:04", "00:50:04")
f.out["show bgp summary"] = f.out["show bgp summary"].replace("00:00:07", "00:50:07")
run_cycle(dev, f)
types = {a["type"] for a in open_alerts(dev)}
assert {P.T_ISIS, P.T_LDP, P.T_BFD, P.T_OSPFMISS, P.T_ROUTEMISS, P.T_EXPECTED} <= types, types
ok(f"one cycle raised: {sorted(types)}")
assert len(store.get_all_tickets()) >= 1 and all(a.get('incident_id') for a in open_alerts(dev))
ldp_a = open_alerts(dev, P.T_LDP)[0]
assert "10.9.9.9" in ldp_a["description"] and "never come up" in ldp_a["description"], ldp_a["description"]
exp_a = open_alerts(dev, P.T_EXPECTED)[0]
assert "5.5.5.5" in exp_a["description"], exp_a["description"]
isis_a = open_alerts(dev, P.T_ISIS)[0]
assert "R3" in isis_a["description"] and isis_a["interface"] == "Gi0/2"
ok("IS-IS / LDP / BFD / OSPF-missing / required-route / expected-neighbor each raise an alert (grouped into one incident/ticket by the correlation engine), interface recorded")

# heal everything -> alerts clear after ALERT_CLEAR_AFTER good cycles
f.out["show clns neighbors"] = ISIS_IOS.replace("Init   27", "Up     27")
f.out["show bfd neighbors"] = BFD_IOS.replace("2/0           Down      Down", "2/2           Up        Up")
f.out["show ip ospf interface brief"] = OSPF_IF.replace("P2P   0/0", "P2P   1/1")
f.out["show mpls ldp neighbor"] = LDP_IOS.replace("Nonexistent", "Oper").replace("00:00:01", "00:30:01") + """    Peer LDP Ident: 10.9.9.9:0; Local LDP Ident 10.0.0.1:0
        State: Oper; Msgs sent/rcvd: 4/4; Downstream
        Up time: 00:09:00
"""
f.out["show ip route 10.1.0.0/16"] = "Routing entry for 10.1.0.0/16\n  Known via \"ospf 1\""
f.out["show ip ospf neighbor"] += "5.5.5.5  1  FULL/DR  00:00:35  10.1.5.2  Gi0/5\n"
for _ in range(store.ALERT_CLEAR_AFTER + 1):
    tick(10); run_cycle(dev, f)
left = {a["type"] for a in open_alerts(dev)}
assert not (left & {P.T_ISIS, P.T_BFD, P.T_OSPFMISS, P.T_ROUTEMISS, P.T_EXPECTED, P.T_LDP}), left
ok("alerts auto-clear once the device is healthy")

# ═══ 7. silent failures: SSH dead / no output / unsupported command ═════════════
fresh_memory(); store._alerts.clear(); store._tickets.clear(); store._health_state.clear()
dev = mk_device("BLIND1", "cisco_ios")
dead = Fake()
for c in ("show bgp summary", "show ip ospf neighbor", "show lldp neighbors detail"):
    dead.out[c] = Exception("Socket is closed")
for i in range(P.CHECK_FAIL_AFTER - 1):
    tick(10); run_cycle(dev, dead)
assert not open_alerts(dev, P.T_BLIND), "must not alert on a single blip"
tick(10); run_cycle(dev, dead)
assert open_alerts(dev, P.T_BLIND), "unreadable device N checks in a row must raise an alert (used to be skipped silently)"
ok("SSH failing / empty output N times in a row -> 'Monitoring Check Failed' ticket (was: skipped, no ticket)")
good = Fake(); good.out["show bgp summary"] = BGP_IOS.replace("10.0.0.3", "10.0.0.9").replace("Idle", "5")
good.out["show ip ospf neighbor"] = "2.2.2.2  1  FULL/DR  00:00:35  10.1.1.2  Gi0/1\n"
good.out["show lldp neighbors detail"] = ""          # empty answer = no LLDP neighbors, NOT a failure
good.out["show clock"] = "*10:00:00.000 UTC Tue Oct 6 2026"
for _ in range(store.ALERT_CLEAR_AFTER + 1):
    tick(10); run_cycle(dev, good)
assert not open_alerts(dev, P.T_BLIND)
ok("...and clears itself when the device is readable again (an empty LLDP answer on a live CLI is NOT a failure)")

fresh_memory(); store._alerts.clear(); store._health_state.clear()
dev = mk_device("BLIND2", "cisco_ios")
mute = Fake()                                     # SSH logs in but every command returns nothing
for _ in range(P.CHECK_FAIL_AFTER + 1):
    tick(10); run_cycle(dev, mute)
assert open_alerts(dev, P.T_BLIND), "a device that returns nothing to ANY command must raise the blind-spot alert"
ok("device that logs in but returns nothing for every command -> 'Monitoring Check Failed'")

fresh_memory(); store._alerts.clear(); store._health_state.clear()
dev = mk_device("UNSUP1", "cisco_ios")
u = Fake(); u.out["show clock"] = "*10:00 UTC"; u.out["show clns neighbors"] = "% Invalid input detected at '^' marker."
for _ in range(5):
    tick(10); run_cycle(dev, u)
assert not open_alerts(dev, P.T_BLIND) and u.calls.count("show clns neighbors") == 1
ok("a command the platform does not have is NOT a failure, and is not re-sent every 10 s")

dev = mk_device("DOWN1", "cisco_ios", status="down")
nf = Fake(); run_cycle(dev, nf); assert nf.calls == []
ok("fully-down device is left to the Device Unreachable ticket (no 15 s SSH timeouts in the fast loop)")

# ═══ 8. OSPF neighbor memory is persistent + vanished neighbor keeps its interface ═
fresh_memory(); store._alerts.clear(); store._health_state.clear()
dev = mk_device("OSPFM1", "cisco_ios")
g = Fake(); g.out["show ip ospf neighbor"] = "2.2.2.2  1  FULL/DR  00:00:35  10.1.1.2  Gi0/1\n"
g.out["show bgp summary"] = "x"; g.out["show lldp neighbors detail"] = ""
run_cycle(dev, g)
P.memory.save(); P.memory = P._Memory(P.memory.path)                 # backend restart
g.out["show ip ospf neighbor"] = "Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
tick(10); run_cycle(dev, g)
a = open_alerts(dev, "OSPF Neighbor Flap")
assert a and "2.2.2.2" in a[0]["description"] and a[0]["interface"] == "Gi0/1", a
ok("OSPF neighbor cut right after a backend restart is still caught, with its interface for the fix")

# ═══ 9. Diagnose: verification is real, remediation runs ═════════════════════
streamed = []
on = streamed.append
dev = mk_device("FIX1", "cisco_ios")
isis_alert = {"id": "a1", "type": P.T_ISIS, "device_id": dev["id"], "device_name": "FIX1", "severity": "P2",
              "description": "IS-IS problem: IS-IS neighbor R3 is init on Gi0/2 on FIX1.", "interface": "Gi0/2"}
state = {"healed": False}
def fake_run(device, cmd):
    if cmd == "show clns neighbors":
        return ISIS_IOS.replace("Init   27", "Up     27") if state["healed"] else ISIS_IOS
    if cmd == "clear clns neighbors":
        state["healed"] = True
        return ""
    return ""
diagnostics.run_command = fake_run
diagnostics.time = __import__("time"); __import__("time").sleep = lambda s: None
res = diagnostics._auto_remediate_protocol(dev, isis_alert, on)
assert res and res["success"] and res["commands"][0]["command"] == "clear clns neighbors", res
assert streamed[-1]["type"] == "remediation_complete" and streamed[-1]["success"]
ok("Diagnose fixes an IS-IS adjacency: reads state, resets, re-reads the table, reports success")

streamed.clear(); state["healed"] = None
state_ok = {"n": 0}
def already_up(device, cmd):
    return ISIS_IOS.replace("Init   27", "Up     27")
diagnostics.run_command = already_up
res = diagnostics._auto_remediate_protocol(dev, isis_alert, on)
assert res["success"] and not res["commands"] and "already up" in streamed[-1]["message"]
ok("Diagnose on a self-recovered session changes nothing and says so")

streamed.clear()
bad = lambda device, cmd: "R3 Gi0/2 aabb Init 27 L2 IS-IS" if cmd == "show clns neighbors" else ""
diagnostics.run_command = bad
diagnostics.disconnect = lambda *_: None
diagnostics._run_fix_commands = lambda d, cmds, on_stream: ([{"command": c, "output": "", "status": "ok"} for c in cmds], False)
res = diagnostics._auto_remediate_protocol(dev, isis_alert, on)
assert not res["success"] and any(c["command"] == "interface Gi0/2" for c in res["commands"]), res
ok("if the reset does not help, the interface is bounced as the last step — and a failure is reported honestly")

streamed.clear()
import services.ssh as sshmod
calls = {"disc": 0}
sshmod.disconnect = lambda *_: calls.__setitem__("disc", calls["disc"] + 1)
diagnostics.disconnect = sshmod.disconnect
sshmod.test_connection = lambda d: {"reachable": True, "sshOk": True, "error": None}
diagnostics.run_command = lambda d, c: "Router uptime is 3 days"
blind_alert = {"id": "a2", "type": P.T_BLIND, "device_id": dev["id"], "device_name": "FIX1", "severity": "P3", "description": "blind"}
res = diagnostics._auto_remediate_monitoring(dev, blind_alert, on)
assert res["success"] and calls["disc"] == 1
sshmod.test_connection = lambda d: {"reachable": True, "sshOk": False, "error": "Auth failed: bad password"}
res = diagnostics._auto_remediate_monitoring(dev, blind_alert, on)
assert not res["success"] and "credentials" in streamed[-1]["message"]
ok("'Monitoring Check Failed' Diagnose reconnects SSH and proves a command works; tells you when credentials are the cause")

# ═══ 10. syslog classification of the new protocols (short flaps instantly) ═══
from services import syslog_listener as SL
cases = {
    "%CLNS-5-ADJCHANGE: ISIS: Adjacency to R2 (Gi0/1) Down, hold time expired": "IS-IS Adjacency Down",
    "RPD_ISIS_ADJDOWN: IS-IS lost L2 adjacency to R2 on ge-0/0/0.0, reason: expired": "IS-IS Adjacency Down",
    "%LDP-5-NBRCHG: LDP Neighbor 10.0.0.2:0 (1) is DOWN (Session KeepAlive Timer expired)": "LDP Session Down",
    "%BFD-6-BFD_SESS_DOWN: BFD session to neighbor 10.1.1.2 on interface Gi0/1 has gone down": "BFD Session Down",
    "%OSPF-5-ADJCHG: Process 1, Nbr 2.2.2.2 on Gi0/1 from FULL to DOWN, Neighbor Down: BFD node down": "OSPF Neighbor Flap",
    "%BGP-5-ADJCHANGE: neighbor 10.0.0.2 Down BGP Notification sent": "BGP Session Down",
}
for msg, want in cases.items():
    got = SL._routing_event(msg)
    assert got and got[0] == want, (msg, got)
ok("syslog: IS-IS / LDP / BFD down messages become tickets instantly; an OSPF message that mentions BFD stays OSPF")

# ═══ 11. save-config helper + injection-safe API validation ═══════════════════
class Conn:
    def __init__(self): self.sent = []
    def send_command_timing(self, c, read_timeout=0):
        self.sent.append(c)
        return "Destination filename [startup-config]? " if c.startswith("copy") and len(self.sent) == 1 else "[OK]"
c = Conn()
out = sshmod.save_config(c, "cisco_nxos")
assert c.sent == ["copy running-config startup-config", "\n"], c.sent
assert sshmod.save_config(Conn(), "cisco_xr").startswith("(committed")
ok("'copy running-config startup-config' answers the filename prompt instead of timing out; commit platforms skipped")

with app.test_request_context():
    pass
from routes.protocols import bp as pbp
a2 = Flask("t"); a2.register_blueprint(pbp)
cl = a2.test_client()
d = mk_device("API1")
assert cl.put(f"/api/protocols/{d['id']}/expected", json={"neighbors": {"ospf": ["1.1.1.1; reload"]}}).status_code == 400
assert cl.put(f"/api/protocols/{d['id']}/expected", json={"neighbors": {"nope": ["x"]}}).status_code == 400
assert cl.put(f"/api/protocols/{d['id']}/expected", json={"routes": ["10.0.0.0/8; reload"]}).status_code == 400
store.save_device_to_yaml = lambda *a, **k: None
r = cl.put(f"/api/protocols/{d['id']}/expected", json={"neighbors": {"ospf": ["1.1.1.1"]}, "routes": ["10.0.0.0/8"]})
assert r.status_code == 200 and d["expected_neighbors"] == {"ospf": ["1.1.1.1"]}
assert cl.get("/api/protocols/nope").status_code == 404
ok("API validates input (no command injection) and stores expected neighbors / required routes")

print(f"\nALL OK ({ok_count} checks)")
