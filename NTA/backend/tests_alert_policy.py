"""
Tests for services/alert_policy.py — the guarantee that "session down", "optical laser
off" and "ssh unreachable" noise from non-real devices never becomes an alarm, a ticket
or a notification, from ANY collector.   Run:  python tests_alert_policy.py
No device, network or real database needed; never touches instance/ files.
"""
import os, sys, json, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp()
os.environ.update({
    "DATABASE_URL": "sqlite:///:memory:", "PROTOCOL_MEMORY_FILE": f"{tmp}/mem.json",
    "OPTICAL_MISSING_CYCLES": "3",
})
for k in ("SUPPRESSED_ALERT_TYPES", "ALLOWED_ALERT_TYPES", "SIMULATED_SUPPRESSED_TYPES", "ALERT_POLICY_ENABLED"):
    os.environ.pop(k, None)

from flask import Flask
import store
from services import correlation, notifier, settings, alert_policy, poller, health, optical

# These checks describe GROUPED mode (related alarms share one ticket), so pin it here.
_real_settings_get = settings.get
settings.get = lambda k: False if k == "ticket_per_alarm" else _real_settings_get(k)
from services import trap_listener, syslog_listener

settings._PATH = f"{tmp}/settings.json"       # never write the real instance/settings.json
settings._load()

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)

sent = []
notifier.notify = lambda ev, t: sent.append((ev, t["id"]))
emitted = []
for mod in (poller, health, trap_listener, syslog_listener):
    mod._broadcast_fn = lambda ev, data: emitted.append((ev, data))

n = 0
def ok(msg):
    global n; n += 1; print(f"{n:>2} ok: {msg}")

def dev(name, simulated=False):
    d = {"id": f"id-{name}", "name": name, "ip": "10.200.255.9", "device_type": "cisco_ios", "status": "up",
         "ssh_user": "u", "ssh_pass": "p", "ssh_port": 22, "simulated": simulated}
    store._devices[d["id"]] = d
    return d

def raw(d, typ, sev="P1", subtype="", iface=""):
    return correlation.raise_alert(dict(device_id=d["id"], device_name=d["name"], severity=sev, type=typ,
                                        subtype=subtype, interface=iface, description=f"{typ} on {d['name']}"))

def open_tickets():
    return [t for t in store.get_all_tickets() if t["status"] != "resolved"]

def reset():
    for t in list(store.get_all_tickets()):
        store._tickets.pop(t["id"], None)
    store._alerts.clear(); store._incidents.clear()
    sent.clear(); emitted.clear(); alert_policy.reset_stats()

R1 = dev("RR1")

# 1 ── the three reported noise classes are dropped at the single choke point ──────────
NOISE = ["BGP Session Down", "LDP Session Down", "BFD Session Down", "Optical Tx Laser Off",
         "SSH Unreachable", "SSH Unavailable (monitored via SNMP)", "Monitoring Check Failed"]
for t in NOISE:
    r = raw(R1, t)
    assert r.get("suppressed") and r["id"] is None, t
assert not store.get_all_alerts(include_resolved=True) and not store.get_all_tickets() and not sent
ok("session-down / laser-off / ssh-unreachable alerts create no alarm, no ticket, no notification")

# 2 ── real faults still go through ───────────────────────────────────────────────────
for t in ("Link Down", "Optical Rx Power Low", "Device Unreachable", "BGP Prefix Loss", "Optical Signal Lost (LOS)"):
    a = raw(R1, t, subtype=f"{t}: x")
    assert a["id"] and not a.get("suppressed"), t
assert len(open_tickets()) >= 1 and sent
ok("genuine faults (Link Down, LOS, Rx low, Device Unreachable, BGP prefix loss) still raise tickets")
reset()

# 3 ── wildcard matching is case-insensitive and also checks the sub-type ───────────────
assert alert_policy.check("bgp session down")
assert alert_policy.check("X", subtype="OSPF Session Down: nbr 1.1.1.1")
assert not alert_policy.check("Session Flap")           # no 'Session Down' substring
assert not alert_policy.check("Link Down")
ok("patterns are case-insensitive wildcards and match type or sub-type")

# 4 ── every collector entry point, not just the choke point ───────────────────────────
dev_a = dev("PE1")
poller._create_alert_if_needed(dev_a, "P3", "SSH Unavailable (monitored via SNMP)", "x")
poller._create_alert_if_needed(dev_a, "P1", "SSH Unreachable", "x")
for _ in range(5):
    health._raise_alert(dev_a, "BGP Session Down", "P1", "peer down")
    health._raise_alert(dev_a, "Monitoring Check Failed", "P2", "unreadable")
    health._raise_alert(dev_a, "LDP Session Down", "P2", "x")
    optical._raise(dev_a, "P1", "Optical Tx Laser Off", "Gi0/0", "laser dead")
trap_listener._raise_alert(dev_a, "BGP Session Down", "P1", "trap")
syslog_listener._raise_routing_alert(dev_a, "BFD Session Down", "P2", "syslog")
syslog_listener._raise_alert(dev_a, "LDP Session Down", "P2", "syslog", "LDP Session Down:x")
assert not store.get_all_alerts(include_resolved=True) and not store.get_all_tickets()
assert not [e for e in emitted if e[0] == "alert:new"], emitted
assert not sent
ok("poller, health/routing, optical, SNMP-trap and syslog paths all drop them (nothing stored, nothing pushed live)")

# 5 ── a dropped alert coming back from raise_alert never reaches the dashboard stream ──
r = raw(dev_a, "BGP Session Down")
poller._emit("alert:new", r); health._emit("alert:new", r); optical._emit("alert:new", r)
assert not [e for e in emitted if e[0] == "alert:new"]
ok("suppressed results are never broadcast as live alerts")

# 6 ── stats API data ─────────────────────────────────────────────────────────────────
st = alert_policy.stats()
assert st["enabled"] and st["dropped_total"] >= 1 and any(r["type"] == "BGP Session Down" for r in st["dropped"])
ok("dropped alerts are counted per device/type for the status API")
reset()

# 7 ── simulated devices: extra classes dropped ONLY on that device ────────────────────
lab, real = dev("lab-sw", simulated=True), dev("real-sw", simulated=False)
for t in ("Optical Rx Power Low", "Transceiver Not Reporting", "Fibre Cut (OTDR)", "Device Unreachable",
          "BGP Session Flap", "SSH Unreachable"):
    assert raw(lab, t, subtype=f"{t}:x").get("suppressed"), t
    assert not raw(real, t, subtype=f"{t}:x").get("suppressed") or t == "SSH Unreachable", t
assert raw(lab, "Link Down", subtype="Link Down: Gi0/1").get("id"), "simulated devices still alert on Link Down"
ok("`simulated: true` drops optical/reachability/session classes for that device only")
reset()

# 8 ── allow-list wins ────────────────────────────────────────────────────────────────
os.environ["ALLOWED_ALERT_TYPES"] = "BGP Session Down"
assert raw(R1, "BGP Session Down").get("id")
assert raw(R1, "LDP Session Down").get("suppressed")
del os.environ["ALLOWED_ALERT_TYPES"]
reset()
ok("ALLOWED_ALERT_TYPES overrides the suppress list")

# 9 ── runtime settings: edit without restart, validated, persisted ────────────────────
snap, err = settings.update({"suppressed_alert_types": "Link Down*; Foo*\nBar*"})
assert not err and snap["suppressed_alert_types"] == "Link Down*,Foo*,Bar*", snap
assert raw(R1, "Link Down", subtype="Link Down: Gi1").get("suppressed")
assert not raw(R1, "BGP Session Down").get("suppressed"), "list is replaced, not merged"
assert json.load(open(settings._PATH))["suppressed_alert_types"] == "Link Down*,Foo*,Bar*"
_, err = settings.update({"suppressed_alert_types": "x" * 200})
assert err
snap, _ = settings.update({"suppressed_alert_types": ""})
assert not raw(R1, "SSH Unreachable").get("suppressed")
settings.update({"suppressed_alert_types": "*Session Down*,Optical Tx Laser Off*,SSH Unreachable*,SSH Unavailable*,Monitoring Check Failed*"})
reset()
ok("rules are editable at runtime (Settings), validated, saved; empty list = suppress nothing")

# 10 ── master switch ─────────────────────────────────────────────────────────────────
os.environ["ALERT_POLICY_ENABLED"] = "false"
assert raw(R1, "BGP Session Down").get("id")
del os.environ["ALERT_POLICY_ENABLED"]
reset()
ok("ALERT_POLICY_ENABLED=false turns the policy off")

# 11 ── purge: legacy tickets closed, real ones kept, users untouched ──────────────────
os.environ["ALERT_POLICY_ENABLED"] = "false"
old1 = raw(R1, "BGP Session Down"); old2 = raw(dev("RR2"), "LDP Session Down", sev="P2")
real_t = raw(dev("SW9"), "Link Down", subtype="Link Down: Gi0/9")
mixed_dev = dev("MIX")
m1 = raw(mixed_dev, "BGP Session Down")            # opens the incident/ticket
m2 = raw(mixed_dev, "Link Down", subtype="Link Down: Gi0/1")   # joins it: a REAL fault under the same ticket
t_legacy = store.add_ticket({"title": "RR9 — SSH Unreachable", "device_name": "RR9", "severity": "P2"})  # fallback title order
del os.environ["ALERT_POLICY_ENABLED"]
before = len(open_tickets())
res = correlation.purge_suppressed()
titles = {t["title"] for t in open_tickets()}
assert res["closed_tickets"] == 3, res
assert "BGP Session Down — RR1" not in titles and "LDP Session Down — RR2" not in titles
assert "RR9 — SSH Unreachable" not in titles
assert any(t.startswith("Link Down") for t in titles), "real Link Down ticket must stay"
assert any("MIX" in t for t in titles), "ticket that also holds a real alarm must stay"
closed = store.get_ticket(store.ticket_for_alert(old1)["id"])
assert closed["status"] == "resolved" and "auto-closed" in (closed.get("notes") or "").lower(), closed
assert correlation.purge_suppressed() == {"closed_tickets": 0, "closed_alerts": 0}, "idempotent"
ok("purge closes legacy noisy tickets (with a note), keeps real/mixed ones, and is idempotent")
reset()

# 12 ── purge never touches users ─────────────────────────────────────────────────────
import models
with app.app_context():
    from db import db
    db.session.add(models.User(username="keep-me", email="k@example.com", role="Manager"))
    db.session.commit()
correlation.purge_suppressed()
with app.app_context():
    assert models.User.query.filter_by(email="k@example.com").count() == 1
ok("user records are never touched by the policy or the cleanup")

# 13 ── manual alert API + status API through the real app ─────────────────────────────
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/api.db", "AUTH_ENABLED": "false", "DATA_DIR": tmp,
                   "DEVICES_YAML": f"{tmp}/devices.yaml", "BACKUP_DIR": f"{tmp}/bk"})
open(f"{tmp}/devices.yaml", "w").write("devices:\n- name: R1\n  ip: 10.1.1.1\n  device_type: cisco_ios\n  username: u\n  password: p\n  simulated: true\n")
import importlib
nta = importlib.import_module("app")
c = nta.app.test_client()
d0 = [d for d in store.get_all_devices() if d["name"] == "R1"][0]
assert d0["simulated"] is True, "devices.yaml `simulated` flag is loaded"
r = c.post("/api/alerts", json=dict(device_id=d0["id"], device_name="R1", severity="P1", type="BGP Session Down", description="x"))
assert r.status_code == 202 and r.get_json()["suppressed"], r.get_data(as_text=True)
r = c.post("/api/alerts", json=dict(device_id=d0["id"], device_name="R1", severity="P1", type="Link Down",
                                    subtype="Link Down: Gi1", description="x"))
assert r.status_code == 201
body = c.get("/api/alert-policy").get_json()
assert body["enabled"] and "*session down*" in body["suppressed_types"]
assert c.post("/api/alert-policy/purge").status_code == 200
store.save_device_to_yaml({**d0, "simulated": True})
assert "simulated: true" in open(f"{tmp}/devices.yaml").read(), "flag survives a device edit"
ok("POST /api/alerts answers 202 for suppressed types; /api/alert-policy reports rules; simulated flag round-trips")

print(f"\nALL OK ({n} checks)")
