import os, sys, time
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
from flask import Flask
import store
from services import correlation, settings

# These checks describe GROUPED mode (related alarms share one ticket), so pin it here.
_real_settings_get = settings.get
settings.get = lambda k: False if k == "ticket_per_alarm" else _real_settings_get(k)

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)

# notifier calls out; stub it
from services import notifier
sent = []
notifier.notify = lambda ev, t: sent.append((ev, t["id"]))

A = dict(device_id="d1", device_name="sw1", severity="P1", type="Link Down",
         subtype="", interface="Gi0/1", description="Gi0/1 down")

a1 = correlation.raise_alert(dict(A))
assert len(store.get_all_tickets()) == 1, "first alert -> 1 ticket"
t = store.get_all_tickets()[0]

# 1. same issue raised again while open -> NO new alert/ticket, occurrences++
a2 = correlation.raise_alert(dict(A))
a3 = correlation.raise_alert(dict(A))
assert a2.get("duplicate") and a3.get("duplicate")
assert len(store.get_all_tickets()) == 1
assert len(store.get_all_alerts(include_resolved=True)) == 1
assert store.get_ticket(t["id"])["occurrences"] == 3, store.get_ticket(t["id"])["occurrences"]
print("1 ok: duplicates counted, still 1 ticket, occurrences=3")

# 2. long-running incident (> correlation window) + same issue: still no dup
for inc in store.get_all_incidents(): inc["created_at"] = "2000-01-01T00:00:00"; inc["updated_at"] = "2000-01-01T00:00:00"
correlation.raise_alert(dict(A))
assert len(store.get_all_tickets()) == 1
print("2 ok: old incident, same issue -> no dup ticket")

# 3. resolve then re-raise within reopen window -> reopen same ticket
store.resolve_ticket(t["id"])
assert store.get_ticket(t["id"])["status"] == "resolved"
a4 = correlation.raise_alert(dict(A))
tk = store.get_all_tickets()
assert len(tk) == 1 and tk[0]["status"] == "open" and tk[0]["reopen_count"] == 1, tk
assert tk[0]["alert_id"] == a4["id"]
assert ("ticket_reopened", t["id"]) in sent
print("3 ok: flap reopened", t["id"], "reopen_count=1")

# 4. resolve, reopen window expired -> new ticket
store.resolve_ticket(t["id"])
store.get_ticket(t["id"])["resolved_at"] = "2000-01-01T00:00:00"
correlation.raise_alert(dict(A))
print([(t["id"],t["status"],t["resolved_at"],t["fingerprint"]) for t in store.get_all_tickets()], [(i["status"],i["ticket_id"]) for i in store.get_all_incidents(True)]); assert len(store.get_all_tickets()) == 2
print("4 ok: after window -> new ticket (2 total)")

# 5. different issue on same device joins incident, no new ticket
B = dict(A, type="Interface Errors", interface="Gi0/2", severity="P2")
n = len(store.get_all_tickets())
correlation.raise_alert(B)
print("5 tickets before/after different type:", n, len(store.get_all_tickets()))

# 6. settings validation
s, err = settings.update({"reopen_window_seconds": -5}); assert err
s, err = settings.update({"notify_severities": "P1,PX"}); assert err
s, err = settings.update({"reopen_window_seconds": 600, "notify_severities": "p1,p2,p3"}); assert not err and s["notify_severities"] == "P1,P2,P3"
print("6 ok settings validated")

# 7. manual reopen via PATCH endpoint + validation
from routes.tickets import bp as tbp
from flask import g
app.register_blueprint(tbp)
# production puts auth.enforce() in front of every route; this bare app has none, and team scoping
# deliberately shows nothing to an unknown caller, so identify the test client as an admin.
app.before_request(lambda: setattr(g, "user", {"username": "tester", "role": "admin"}))
c = app.test_client()
tid = [t for t in store.get_all_tickets() if t["status"]!="resolved"][0]["id"]
r = c.patch(f"/api/tickets/{tid}", json={"severity":"P9"}); assert r.status_code==400, r.json
r = c.patch(f"/api/tickets/{tid}", json={"title":"  "}); assert r.status_code==400
r = c.patch(f"/api/tickets/{tid}", json={"id":"x"}); assert r.status_code==400
r = c.patch(f"/api/tickets/{tid}", json={"title":"Edited title","assigned_to":"Raja","notes":"checked cable","severity":"P2"}); assert r.status_code==200 and r.json["title"]=="Edited title" and r.json["assigned_to"]=="Raja"
r = c.patch(f"/api/tickets/{tid}", json={"status":"resolved"}); assert r.json["status"]=="resolved"
assert not [a for a in store.get_all_alerts() if a["device_id"]=="d1" and a["type"]=="Link Down"], "alert resolved with ticket"
r = c.patch(f"/api/tickets/{tid}", json={"status":"open"}); assert r.json["status"]=="open" and r.json["resolved_at"] is None
assert [a for a in store.get_all_alerts() if a["id"]==r.json["alert_id"]], "alert back on Issues page"
print("7 ok: PATCH validation, resolve + reopen keep alert/incident in sync")
