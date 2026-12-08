"""
Team confidentiality + password change, tested against the REAL Flask app.

  * a team member sees only the tickets / alarms / incidents / logs / live events of THEIR team
  * another team's ticket id answers 404 (not 403) on every endpoint, so ids cannot be probed
  * admins / managers see everything; an operator with no team sees nothing (deny by default)
  * the live event stream (SSE) is filtered per user
  * every signed-in user can change their own password; wrong guesses are rate limited

Run:  python tests_team_scope.py
"""
import os, sys, tempfile, json

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp()
os.environ.update({
    "DATABASE_URL": f"sqlite:///{tmp}/t.db", "AUTH_ENABLED": "true", "ADMIN_USERNAME": "boss",
    "ADMIN_PASSWORD": "Correct-Horse-9", "SECRET_KEY": "x" * 48, "DATA_DIR": tmp, "BACKUP_DIR": f"{tmp}/bk",
    "PROTOCOL_MEMORY_FILE": f"{tmp}/mem.json", "DEVICES_YAML": f"{tmp}/devices.yaml", "LOGIN_MAX_FAILURES": "5",
    "ALERT_POLICY_ENABLED": "false", "TICKET_PER_ALARM": "true",
})
open(f"{tmp}/devices.yaml", "w").write("devices:\n- name: R1\n  ip: 10.1.1.1\n  device_type: cisco_ios\n  username: u\n  password: p\n")

import app as nta, store, models, auth
from db import db
from services import notifier, correlation, access
notifier.notify = lambda *a, **k: None
c = nta.app.test_client()

n = 0
def ok(msg):
    global n; n += 1; print(f"{n:>2} ok: {msg}")

def login(u, p): return c.post("/api/auth/login", json={"username": u, "password": p})
def H(tok): return {"Authorization": f"Bearer {tok}"}

admin = login("boss", "Correct-Horse-9").get_json()["token"]

# ── people: contacts (team) + dashboard logins (email) ───────────────────────
PEOPLE = [("ravi@x.com", "Ravi", "Optical"), ("pras@x.com", "Prasanna", "Routing"),
          ("boss2@x.com", "Boss Two", "Manager"), ("legacy@x.com", "Old Timer", "NOC Operator")]
with nta.app.app_context():
    for email, name, team in PEOPLE:
        db.session.add(models.User(username=name, email=email, role=team))
    db.session.commit()
tokens = {}
for email, name, team in PEOPLE + [("lonely@x.com", "Lonely", "")]:
    role = "admin" if team == "Manager" else "operator"
    r = c.post("/api/auth/users", json={"username": email, "password": "Passw0rd-" + name, "role": role}, headers=H(admin))
    assert r.status_code == 201, r.get_data(as_text=True)
    tokens[email] = login(email, "Passw0rd-" + name).get_json()["token"]
c.post("/api/auth/users", json={"username": "vera", "password": "Passw0rd-vera", "role": "viewer"}, headers=H(admin))
tokens["vera"] = login("vera", "Passw0rd-vera").get_json()["token"]
optical_t, routing_t, manager_t, legacy_t, lonely_t, viewer_t = (tokens[k] for k in
    ("ravi@x.com", "pras@x.com", "boss2@x.com", "legacy@x.com", "lonely@x.com", "vera"))

# ── issues: one optical, one routing ─────────────────────────────────────────
dev = store.get_all_devices()[0]
def raise_(typ, desc, iface):
    return correlation.raise_alert(dict(device_id=dev["id"], device_name=dev["name"], severity="P2", type=typ,
                                        subtype=typ, interface=iface, description=desc))
a_opt = raise_("Optical Rx Power Low", "Optical Rx power is low on the transceiver", "Gi0/1")
a_rte = raise_("BGP Session Down", "BGP neighbor 10.0.0.2 is down", "")
with nta.app.app_context():
    correlation.ensure_tickets()
t_opt, t_rte = store.ticket_for_alert(a_opt), store.ticket_for_alert(a_rte)
assert t_opt and t_rte and t_opt["id"] != t_rte["id"]
assert access.ticket_domain(t_opt) == "Optical" and access.ticket_domain(t_rte) == "Routing"
ok("fixture: an Optical ticket and a Routing ticket exist")

def ids(resp): return {x["id"] for x in resp.get_json()}

# 1 — tickets list
assert ids(c.get("/api/tickets", headers=H(optical_t))) == {t_opt["id"]}
assert ids(c.get("/api/tickets", headers=H(routing_t))) == {t_rte["id"]}
assert ids(c.get("/api/tickets", headers=H(admin))) >= {t_opt["id"], t_rte["id"]}
assert ids(c.get("/api/tickets", headers=H(manager_t))) >= {t_opt["id"], t_rte["id"]}
ok("tickets list: Optical sees only Optical, Routing only Routing, admin and manager see all")

# 2 — alarms
assert ids(c.get("/api/alerts", headers=H(optical_t))) == {a_opt["id"]}
assert ids(c.get("/api/alerts", headers=H(routing_t))) == {a_rte["id"]}
ok("alarms list is scoped the same way")

# 3 — direct access to another team's ticket / alarm is a 404 on every endpoint
other = t_rte["id"]
for method, url, body in [("get", f"/api/tickets/{other}", None), ("get", f"/api/tickets/{other}/metrics", None),
                          ("get", f"/api/tickets/for-alert/{a_rte['id']}", None),
                          ("patch", f"/api/tickets/{other}", {"notes": "hax"}),
                          ("patch", f"/api/tickets/{other}/resolve", None),
                          ("post", f"/api/tickets/{other}/diagnose", {}),
                          ("patch", f"/api/alerts/{a_rte['id']}/resolve", None),
                          ("patch", f"/api/alerts/{a_rte['id']}/status", {"status": "acknowledged"}),
                          ("post", f"/api/ownership/tickets/{other}/ack", {}),
                          ("post", f"/api/ownership/tickets/{other}/send", {}),
                          ("post", f"/api/diagnostics/run-stream/{a_rte['id']}", {}),
                          ("post", f"/api/diagnostics/run/{a_rte['id']}", {})]:
    r = getattr(c, method)(url, headers=H(optical_t), **({"json": body} if body is not None else {}))
    assert r.status_code == 404, (method, url, r.status_code)
assert store.get_ticket(other)["status"] != "resolved" and not store.get_ticket(other).get("notes")
ok("another team's ticket/alarm: 404 on read, edit, resolve, ack, mail, diagnose — nothing was changed")

# 4 — their own still works
r = c.patch(f"/api/tickets/{t_opt['id']}", json={"notes": "checked the fibre"}, headers=H(optical_t))
assert r.status_code == 200 and r.get_json()["notes"] == "checked the fibre"
ok("a team member can still work on their own tickets")

# 5 — incidents, health counters, device page, routing history, notification log
inc_ids = {i["id"] for i in store.get_all_incidents()}
seen = ids(c.get("/api/incidents/", headers=H(optical_t)))
assert seen <= inc_ids and all(access.can_see_incident(store.get_incident(i), frozenset({"Optical"})) for i in seen)
assert not any(access.can_see_incident(store.get_incident(i), frozenset({"Optical"})) for i in inc_ids - seen)
h = c.get("/api/health", headers=H(optical_t)).get_json()
assert h["open_alerts"] == 1 and h["open_tickets"] == 1, h
dv = c.get(f"/api/devices/{dev['id']}/overview", headers=H(optical_t)).get_json()
assert {a["id"] for a in dv["alerts"]} == {a_opt["id"]}
assert all(r["ticket_id"] != other for r in c.get("/api/ownership/routing", headers=H(optical_t)).get_json())
assert all(r["ticket_id"] != other for r in c.get("/api/notifications/log", headers=H(optical_t)).get_json())
ok("incidents, health counters, device page, mail history and notification log are scoped too")

# 6 — people with no team
assert c.get("/api/tickets", headers=H(lonely_t)).get_json() == []
assert c.get("/api/alerts", headers=H(lonely_t)).get_json() == []
assert c.get("/api/tickets", headers=H(legacy_t)).get_json() == []
assert len(c.get("/api/tickets", headers=H(viewer_t)).get_json()) >= 2            # viewer: read-only, sees all
ok("operator without a team sees nothing; a legacy-role contact sees nothing; read-only viewer sees all")

# 7 — admin-only cross-team actions
for method, url in [("post", "/api/tickets/dedupe"), ("post", "/api/tickets/assign-unassigned"),
                    ("get", "/api/ownership/owners"), ("get", "/api/ownership/review/1"),
                    ("post", "/api/notifications/test"), ("post", "/api/optical/simulate")]:
    r = getattr(c, method)(url, headers=H(optical_t), **({"json": {}} if method == "post" else {}))
    assert r.status_code == 403, (url, r.status_code)
assert c.post("/api/alerts", json={}, headers=H(optical_t)).status_code == 403
ok("bulk / owner-wide / test actions are admin only")

# 8 — live stream filtering (what each browser is sent)
opt_scope, rte_scope = frozenset({"Optical"}), frozenset({"Routing"})
ev = access.event_visible
assert ev(opt_scope, "ticket:updated", {"id": t_opt["id"]}) and not ev(opt_scope, "ticket:updated", {"id": t_rte["id"]})
assert ev(opt_scope, "alert:new", a_opt) and not ev(opt_scope, "alert:new", a_rte)
assert ev(opt_scope, "alert:resolved", {"id": a_opt["id"]}) and not ev(opt_scope, "alert:resolved", {"id": a_rte["id"]})
assert ev(rte_scope, "log:entry", {"alertId": a_rte["id"]}) and not ev(opt_scope, "log:entry", {"alertId": a_rte["id"]})
assert not ev(opt_scope, "log:entry", {"kind": "x"}), "a log line that cannot be classified is hidden"
assert not ev(opt_scope, "some:unknown", {"id": 1}) and not ev(frozenset(), "ticket:updated", {"id": t_opt["id"]})
assert ev(opt_scope, "device:status", {"id": "d"}) and ev(None, "ticket:updated", {"id": t_rte["id"]})
ok("live events: own team's tickets/alarms/logs pass, other teams' and unknown events are withheld")

got = {"opt": [], "adm": []}
import queue
q_opt, q_adm = queue.Queue(), queue.Queue()
nta._sse_clients[:] = [{"q": q_opt, "scope": opt_scope}, {"q": q_adm, "scope": None}]
nta.broadcast("ticket:updated", {"id": t_opt["id"]}); nta.broadcast("ticket:updated", {"id": t_rte["id"]})
assert q_opt.qsize() == 1 and q_adm.qsize() == 2
nta._sse_clients.clear()
ok("broadcast() delivers per client: Optical browser got 1 of 2 events, admin browser got both")

# 9 — disabling a user ends their access immediately (no waiting for the 12 h token)
uid = next(u["id"] for u in c.get("/api/auth/users", headers=H(admin)).get_json() if u["username"] == "pras@x.com")
c.patch(f"/api/auth/users/{uid}", json={"disabled": True}, headers=H(admin))
assert c.get("/api/tickets", headers=H(routing_t)).status_code == 401
c.patch(f"/api/auth/users/{uid}", json={"disabled": False}, headers=H(admin))
ok("a disabled login is cut off at once")

# 10 — team change takes effect on the very next request
with nta.app.app_context():
    u = models.User.query.filter_by(email="ravi@x.com").first(); u.role = "Routing"; db.session.commit()
assert ids(c.get("/api/tickets", headers=H(optical_t))) == {t_rte["id"]}
with nta.app.app_context():
    u = models.User.query.filter_by(email="ravi@x.com").first(); u.role = "Optical"; db.session.commit()
ok("moving someone to another team changes what they see on the next request")

# ── password change: every role, safely ──────────────────────────────────────
def chg(tok, cur, new): return c.post("/api/auth/change-password", json={"current": cur, "new": new}, headers=H(tok))
assert chg(optical_t, "wrong-current", "Brand-New-Pass-1").status_code == 400
assert chg(optical_t, "Passw0rd-Ravi", "short").status_code == 400
assert chg(optical_t, "Passw0rd-Ravi", "Passw0rd-Ravi").status_code == 400                 # same as current
assert chg(optical_t, "Passw0rd-Ravi", "ravi@x.com").status_code == 400                  # = username
assert chg(optical_t, "Passw0rd-Ravi", "password123").status_code == 400                  # too common
ok("change password rejects: wrong current, too short, unchanged, = username, common password")

r = chg(optical_t, "Passw0rd-Ravi", "Brand-New-Pass-1"); assert r.status_code == 200
new_tok = r.get_json()["token"]
assert c.get("/api/tickets", headers=H(optical_t)).status_code == 401                      # old token dead
assert c.get("/api/tickets", headers=H(new_tok)).status_code == 200                        # fresh token works
assert login("ravi@x.com", "Passw0rd-Ravi").status_code == 401 and login("ravi@x.com", "Brand-New-Pass-1").status_code == 200
ok("a team member changes their own password; old password and old sessions stop working")

assert chg(viewer_t, "Passw0rd-vera", "Another-Strong-9").status_code == 200
ok("a read-only viewer can change their own password too")

for _ in range(5):
    chg(new_tok, "nope-nope-nope", "Whatever-Pass-77")
assert chg(new_tok, "Brand-New-Pass-1", "Whatever-Pass-77").status_code == 429
ok("repeated wrong 'current password' guesses lock the change-password form (429)")

print(f"ALL OK ({n} checks)")
