"""
Tests: optical readings that are NOT real faults must never raise alarms/tickets
(virtual / lab devices, never-lit ports, admin-down ports, garbage values), while a
real loss of light on a port that used to carry light still does.
Run:  python tests_optical_virtual.py      (no device, network or database needed)
"""
import os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["OPTICAL_SEEN_FILE"] = os.path.join(tempfile.mkdtemp(), "seen.json")
os.environ["PROTOCOL_MEMORY_FILE"] = os.path.join(tempfile.mkdtemp(), "mem.json")
os.environ.pop("ALERT_POLICY_ENABLED", None)          # policy ON, as in production

from flask import Flask
import store
from services import notifier, optical

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)
notifier.notify = lambda ev, t: None

n = 0
def ok(msg):
    global n
    n += 1
    print(f"{n:>2} ok: {msg}")

def mk(name, **extra):
    d = {"id": f"id-{name}", "name": name, "ip": "10.0.0.1", "device_type": "arista_eos",
         "status": "up", "ssh_user": "u", "ssh_pass": "p", "ssh_port": 22, **extra}
    store._devices[d["id"]] = d
    return d

def open_alerts(dev):
    return [a for a in store.get_all_alerts() if a["device_id"] == dev["id"] and a["status"] != "resolved"]

def feed(dev, iface, rx, tx=None, temp=None, times=3):
    for _ in range(times):                    # an alarm needs two bad readings in a row
        optical.ingest_reading(dev, iface, rx, tx, temp)
    return optical._reading_for(dev["id"], iface)

# 1. a port that never carried light (empty cage / virtual port) is "Not in use", no alarm
d = mk("LAB1")
r = feed(d, "Ethernet1", -40.0, -40.0)
assert r["status"] == "na" and not open_alerts(d), r
ok("never-lit port -> status 'na', no alarm")

# 2. '-Inf' placeholders from a virtual router behave the same
r = feed(d, "Ethernet2", optical._f("-Inf"), optical._f("- Inf"))
assert r["status"] == "na" and not open_alerts(d)
ok("-Inf placeholder readings are not a fault")

# 3. the same port carrying light is healthy ...
r = feed(d, "Ethernet3", -5.0, -2.0, 40)
assert r["status"] == "ok" and not open_alerts(d)
ok("port with light is healthy")

# 4. ... and when it then goes dark it IS a real fault (loss of light)
feed(d, "Ethernet3", -40.0, -2.0)
assert any(a["type"] == "Optical Signal Lost (LOS)" for a in open_alerts(d)), open_alerts(d)
ok("light lost on a port that had light -> LOS alarm still raised")

# 5. restart: the 'ever lit' memory is on disk, so a dark port is still judged a real fault
optical._seen = None
assert optical._was_lit(optical._key(d["id"], "Ethernet3"))
ok("'ever lit' memory survives a restart")

# 6. administratively shut port is not an optical fault
d2 = mk("LAB2")
optical._mark_lit(optical._key(d2["id"], "Ethernet5"))
store.get_interface_states = lambda dev_id: {"Ethernet5": "admin-down"}
r = feed(d2, "Ethernet5", -40.0, -40.0)
assert r["status"] == "na" and not open_alerts(d2)
store.get_interface_states = lambda dev_id: {}
ok("admin-down port is not alarmed")

# 7. sensor garbage is discarded
d3 = mk("LAB3")
r = feed(d3, "Ethernet1", 120.0, 99.0, 900.0)
assert r["rx"] is None and r["tx"] is None and r["temp"] is None and not open_alerts(d3), r
ok("impossible values (+120 dBm, 900 °C) are dropped, not alarmed")

# 8. device flagged no_optics / simulated: polling is skipped and old optical alarms are closed
d4 = mk("LAB4", no_optics=True)
optical._mark_lit(optical._key(d4["id"], "Ethernet1"))
optical.ingest_reading(d4, "Ethernet1", -40.0, -2.0, simulated=True)       # test tool injects an old alarm
optical.ingest_reading(d4, "Ethernet1", -40.0, -2.0, simulated=True)
optical.collect_dom = lambda device: (_ for _ in ()).throw(AssertionError("must not poll a no_optics device"))
optical.run_optical_cycle()
assert not [a for a in open_alerts(d4) if a["type"].startswith("Optical")], open_alerts(d4)
assert "off" in optical._report["LAB4"]["note"].lower()
ok("no_optics device: not polled, optical alarms closed, panel shows why")

d5 = mk("LAB5", simulated=True)
optical.run_optical_cycle()
assert optical.optics_disabled(d5) and "LAB5" in optical._report
ok("simulated device is treated the same")

# 9. a real device that reports only dark ports gets an explanatory note and no alarms
d6 = mk("VR1")
optical.collect_dom = lambda device: ({"Ethernet1": {"rx": -40.0, "tx": -40.0, "temp": None},
                                       "Ethernet2": {"rx": -40.0, "tx": -40.0, "temp": None}}, "")
for dev in (d, d2, d3, d4, d5):
    dev["status"] = "down"                                                    # poll only VR1
optical.run_optical_cycle()
optical.run_optical_cycle()
assert not open_alerts(d6)
assert "virtual" in optical._report["VR1"]["note"].lower(), optical._report["VR1"]
ok("device whose ports never had light: explained in the panel, no alarms")

# 10. diagnosis of an unused port says so instead of inventing a fibre cut
dg = optical.diagnose(d6, "Ethernet1")
assert dg["verdict"] == "not-applicable"
ok("diagnose() reports 'not applicable' for unused ports")

print(f"\nALL {n} CHECKS PASSED")
