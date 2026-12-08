"""
Tests for: BGP prefix loss / all-down-peers / admin-down handling, and the optical
additions (Rx overload, Tx laser off, optic removed, stale readings, multi-lane,
probable-cause diagnosis).   Run:  python tests_routing_optical.py
No device, network or real database needed.
"""
import os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["ALERT_POLICY_ENABLED"] = "false"   # these tests exercise detection; the policy has its own suite
os.environ["PROTOCOL_MEMORY_FILE"] = os.path.join(tempfile.mkdtemp(), "mem.json")
os.environ["OPTICAL_MISSING_CYCLES"] = "3"
os.environ["OPTICAL_SEEN_FILE"] = os.path.join(tempfile.mkdtemp(), "seen.json")

from flask import Flask
import store
from services import protocols as P, notifier, health, optical

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)
notifier.notify = lambda ev, t: None

CLOCK = [2_000_000.0]
P._now = lambda: CLOCK[0]

n = 0
def ok(msg):
    global n
    n += 1
    print(f"{n:>2} ok: {msg}")

def mk_device(name, dtype="cisco_ios"):
    d = {"id": f"id-{name}", "name": name, "ip": "10.0.0.1", "device_type": dtype,
         "status": "up", "ssh_user": "u", "ssh_pass": "p", "ssh_port": 22}
    store._devices[d["id"]] = d
    return d

def alerts(dev, typ):
    return [a for a in store.get_all_alerts() if a["device_id"] == dev["id"] and a["type"] == typ
            and a["status"] != "resolved"]

class Fake:
    def __init__(self): self.out = {}
    def __call__(self, device, cmd): return self.out.get(cmd, "")

def cycle(dev, fake):
    CLOCK[0] += 10
    health.run_command = fake
    health.check_routing(dev)

HDR = "Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd\n"
def bgp(*rows):
    return HDR + "\n".join(f"{ip:<15} 4        65001     100     100       10    0    0 00:10:00 {st}" for ip, st in rows)

# ═══ ROUTING ═══════════════════════════════════════════════════════════════════
dev = mk_device("R1")
f = Fake(); f.out["show clock"] = "12:00:00"
f.out["show bgp summary"] = bgp(("10.9.0.1", "120"), ("10.9.0.2", "0"))
cycle(dev, f); cycle(dev, f)
assert not alerts(dev, "BGP Prefix Loss"), "healthy peer / peer that never sent prefixes must not alert"
ok("healthy peer and a peer that never sent prefixes: no BGP Prefix Loss alert")

f.out["show bgp summary"] = bgp(("10.9.0.1", "0"), ("10.9.0.2", "0"))
cycle(dev, f)
a = alerts(dev, "BGP Prefix Loss")
assert a and "10.9.0.1" in a[0]["description"] and "was 120" in a[0]["description"], a
assert "10.9.0.2" not in a[0]["description"]
assert not alerts(dev, "BGP Session Down"), "session is Established — must not be reported as down"
ok("Established peer that suddenly sends 0 prefixes -> BGP Prefix Loss (P1), session-down stays quiet")

cycle(dev, f); cycle(dev, f)
assert alerts(dev, "BGP Prefix Loss"), "still lost -> alert stays (remembered value must not drift to 0)"
ok("alert stays open while the prefixes are still gone")

f.out["show bgp summary"] = bgp(("10.9.0.1", "118"), ("10.9.0.2", "0"))
for _ in range(6):
    cycle(dev, f)
assert not alerts(dev, "BGP Prefix Loss"), alerts(dev, "BGP Prefix Loss")
ok("prefixes back -> alert clears")

f.out["show bgp summary"] = bgp(("10.9.0.1", "40"), ("10.9.0.2", "0"))
cycle(dev, f)
assert alerts(dev, "BGP Prefix Loss") and "dropped from 118 to 40" in alerts(dev, "BGP Prefix Loss")[0]["description"]
ok("a >=50% prefix drop is reported with before/after numbers")

dev2 = mk_device("R2")
f2 = Fake(); f2.out["show clock"] = "12:00:00"
f2.out["show bgp summary"] = (HDR +
    "10.8.0.1        4        65001       0       0        1    0    0 never    Active\n"
    "10.8.0.2        4        65002       0       0        1    0    0 never    Idle\n"
    "10.8.0.3        4        65003       0       0        1    0    0 never    Idle (Admin)\n"
    "10.8.0.4        4        65004     100     100       10    0    0 00:10:00        9\n")
cycle(dev2, f2)
a = alerts(dev2, "BGP Session Down")
assert a, "down peers must raise BGP Session Down"
d = a[0]["description"]
assert "10.8.0.1" in d and "10.8.0.2" in d and "10.8.0.3" not in d and "10.8.0.4" not in d, d
ok("ALL down peers are named in one BGP Session Down alert; the admin-shutdown peer is not a fault")

# EOS summary with both PfxRcd and PfxAcc columns
eos = ("  Neighbor V AS MsgRcvd MsgSent InQ OutQ Up/Down State PfxRcd PfxAcc\n"
       "  10.0.0.9 4 65001 100 100 0 0 00:10:00 Estab 7 7\n")
assert P.parse_bgp_prefixes(eos, "eos")["10.0.0.9"]["pfx"] == 7
jn = ("Peer AS InPkt OutPkt OutQ Flaps Last Up/Dwn State|#Active/Received/Accepted/Damped...\n"
      "10.0.0.2 65001 100 100 0 0 10:00 Establ\n  inet.0: 5/9/9/0\n")
assert P.parse_bgp_prefixes(jn, "junos")["10.0.0.2"]["pfx"] == 9
ok("prefix counts parsed on EOS (with PfxAcc) and Junos (indented inet.0 line)")

# ═══ OPTICAL ═══════════════════════════════════════════════════════════════════
od = mk_device("SW1", "arista_eos")
for _ in range(2):
    optical.ingest_reading(od, "Et1", rx=2.5, tx=-2.0, temp=40)
assert alerts(od, "Optical Rx Power High"), "Rx overload must alert"
ok("Rx above the overload limit -> Optical Rx Power High")

for _ in range(2):
    optical.ingest_reading(od, "Et2", rx=-5, tx=-40, temp=40)
assert not alerts(od, "Optical Tx Laser Off") and not alerts(od, "Optical Tx Power Low")
ok("dead laser (Tx at no-light) -> no Tx Laser Off / Tx Low alarm or ticket (removed by request)")

for _ in range(2):
    optical.ingest_reading(od, "Et3", rx=-5, tx=-11, temp=40)
assert [a for a in alerts(od, "Optical Tx Power Low") if a["interface"] == "Et3"], "weak laser must alert"
assert [a for a in alerts(od, "Optical Tx Laser Off") if a["interface"] == "Et3"] == []
ok("weak (not dead) laser still reports Optical Tx Power Low")

JUN = """Physical interface: et-0/0/0, Operational status: up
    Lane 0
      Laser output power                        :  0.5000 mW / -3.01 dBm
      Receiver signal average optical power     :  0.4000 mW / -3.98 dBm
    Lane 1
      Laser output power                        :  0.5000 mW / -3.01 dBm
      Receiver signal average optical power     :  0.0001 mW / -40.00 dBm
"""
r = optical.parse_blocks(JUN)["et-0/0/0"]
assert r["rx"] == -40.0, r
ok("multi-lane optic: the WORST lane is used (a dead lane no longer hides behind a healthy one)")

# optic removed / stale
for i in ("Et10", "Et11"):
    optical.ingest_reading(od, i, rx=-5, tx=-3, temp=40)
rows = {"Et10": {"rx": -5, "tx": -3, "temp": 40}}
for _ in range(2):
    optical._check_missing(od, rows)
assert not alerts(od, "Transceiver Not Reporting"), "must tolerate a missed poll or two"
for _ in range(4):
    optical._check_missing(od, rows)
assert [a for a in alerts(od, "Transceiver Not Reporting") if a["interface"] == "Et11"]
assert not [a for a in alerts(od, "Transceiver Not Reporting") if a["interface"] == "Et10"]
ok("optic that stops reporting -> Transceiver Not Reporting (after a few polls), others untouched")

before = len(alerts(od, "Transceiver Not Reporting"))
optical._check_missing(od, {})        # device returned nothing at all (unsupported / glitch)
assert len(alerts(od, "Transceiver Not Reporting")) == before
ok("an empty answer from the device is not mistaken for 'all optics removed'")

for _ in range(6):
    optical.ingest_reading(od, "Et11", rx=-5, tx=-3, temp=40)
assert not [a for a in alerts(od, "Transceiver Not Reporting") if a["interface"] == "Et11"]
ok("optic comes back -> alert clears")

optical._readings[optical._key(od["id"], "Et10")]["ts"] -= 100000
st = {r["interface"]: r for r in optical.get_state()["interfaces"] if r["device_name"] == "SW1"}
assert st["Et10"]["stale"] and not st["Et11"]["stale"]
ok("old readings are flagged stale in the UI data")

# diagnosis
pd = mk_device("SW2", "arista_eos")
optical._peer_end = lambda did, iface: (pd, "Et1")
optical.get_otdr_results = lambda limit=40: []
store.get_interface_states = lambda did: {}

def setr(dev, iface, rx, tx):
    optical.ingest_reading(dev, iface, rx=rx, tx=tx, temp=40)

dd = mk_device("SW3", "arista_eos")
setr(dd, "Et1", -40, -3); setr(pd, "Et1", -5, -2)
v = optical.diagnose(dd, "Et1")
assert v["verdict"] == "fibre-cut-or-disconnect" and v["confidence"] == "high", v
ok("no light here + far end transmitting -> fibre cut / disconnected cable")

setr(pd, "Et1", -5, -40)
assert optical.diagnose(dd, "Et1")["verdict"] == "far-end-laser-off"
ok("no light here + far-end laser off -> far-end laser (not a fibre cut)")

setr(dd, "Et1", -5, -40)
assert optical.diagnose(dd, "Et1")["verdict"] == "local-laser-dead"
ok("our own Tx dead -> local laser dead")

setr(dd, "Et1", -40, -3); setr(pd, "Et1", -5, -2)
optical.get_otdr_results = lambda limit=40: [{"device_id": dd["id"], "interface": "Et1", "status": "fail",
    "findings": [{"kind": "break", "distance_km": 12.4, "level": "crit", "text": "x"}]}]
v = optical.diagnose(dd, "Et1")
assert v["verdict"] == "fibre-cut" and "12.4" in " ".join(v["actions"]), v
ok("no light + OTDR break -> fibre cut with the distance for the repair crew")
optical.get_otdr_results = lambda limit=40: []

setr(dd, "Et1", -21, -3); setr(pd, "Et1", -5, -2)
v = optical.diagnose(dd, "Et1")
assert v["verdict"] == "excess-path-loss" and "dirty" in v["cause"], v
ok("far Tx fine but Rx low -> excess path loss (dirty connector / bend / splice)")

setr(dd, "Et1", 3.0, -3)
assert optical.diagnose(dd, "Et1")["verdict"] == "rx-overload"
setr(dd, "Et1", -5, -3)
assert optical.diagnose(dd, "Et1")["verdict"] == "healthy"
assert optical.diagnose(dd, "Et99")["verdict"] == "no-data"
ok("overload, healthy and no-data verdicts")

# the cause is written into the ticket text
de = mk_device("SW4", "arista_eos")
setr(pd, "Et1", -5, -2)
optical._peer_end = lambda did, iface: (pd, "Et1")
for _ in range(2):
    setr(de, "Et1", -40, -3)
a = alerts(de, "Optical Signal Lost (LOS)")
assert a and "Probable cause" in a[0]["description"], a
ok("LOS ticket text includes the probable cause")

print(f"\nALL OK ({n} checks)")
