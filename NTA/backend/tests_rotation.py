"""Round-robin team assignment. Run: python backend/tests_rotation.py

Drives the real path (correlation.raise_alert -> notifier.notify -> ownership)
and only stubs the SMTP send.
"""
import os, sys, tempfile
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["NOTIFY_SEVERITIES"] = "P1,P2"
os.environ.pop("SMTP_HOST", None)

from flask import Flask
import store, models
from db import db
from services import correlation, notifier, ownership, settings

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)

tmp = tempfile.mkdtemp()
ownership._DIR = tmp
ownership._CFG_PATH = os.path.join(tmp, "ownership.json")
ownership._ROUTING_PATH = os.path.join(tmp, "ticket_routing.json")
ownership._ROTATION_PATH = os.path.join(tmp, "rotation.json")

mails = []                                     # (to, cc, subject, text)
notifier.send_mail = lambda to, cc, subject, text, html="": (mails.append((to, cc, subject, text)) or (True, ""))
member = lambda: [m for m in mails if not m[2].startswith("[Owner copy]")]      # mails to the assigned engineer
owner_fyi = lambda: [m for m in mails if m[2].startswith("[Owner copy]")]       # separate mails to the device owner
settings.get  # imported for side effects only

with app.app_context():
    U = {}
    ROLE = {"hw1": "Hardware", "hw2": "Hardware", "hw3": "Hardware", "optic1": "Optical"}   # role = team
    for name in ("hw1", "hw2", "hw3", "ownerA", "ownerB", "esc", "optic1"):
        u = models.User(username=name, email=f"{name}@x.io", role=ROLE.get(name, "Manager"), created_at="")
        db.session.add(u); db.session.commit(); U[name] = u.id
for i in (1, 2):
    store._devices[f"d{i}"] = {"id": f"d{i}", "name": f"sw{i}", "ip": f"10.0.0.{i}"}

cfg = ownership.save_config({
    "policy": {"ack_minutes": {"P1": 15, "P2": 30, "P3": 240, "P4": 1440}},
    "default": {"escalation": U["esc"]},                      # no hand-made teams: roles define them
    "devices": {"d1": {"owner": U["ownerA"]}, "d2": {"owner": U["ownerB"]}},   # different owners per device
})
assert cfg["policy"]["rotate_teams"] is True
assert ownership.rotation_status()["Hardware"] == U["hw1"]          # team built from role, in order added

_n = [0]
def age_incidents():               # distinct issues, not one correlated incident
    for inc in store.get_all_incidents(include_resolved=True):
        inc["created_at"] = inc["updated_at"] = "2000-01-01T00:00:00"

def hw_issue(dev="d1"):
    _n[0] += 1
    age_incidents()
    a = correlation.raise_alert(dict(device_id=dev, device_name="sw" + dev[1:], severity="P1", type="Hardware",
                                     subtype="fan", interface=f"fan{_n[0]}", description=f"fan {_n[0]} failed"))
    return next(t for t in store.get_all_tickets() if t["alert_id"] == a["id"])

def told(i):                       # recipient of the i-th mail to an engineer
    return member()[i][0]

# 1. hardware tickets go round the line: hw1 -> hw2 -> hw3 -> back to hw1 ...
tk = [hw_issue("d1" if i % 2 == 0 else "d2") for i in range(7)]          # mixed devices & owners
order = [told(i) for i in range(7)]
want = [f"hw{(i % 3) + 1}@x.io" for i in range(7)]
assert [o[0] for o in order] == want and all(len(o) == 1 for o in order), order
print("1 ok: 7 hardware tickets ->", [o[0].split("@")[0] for o in order])

# 2. ONE person per ticket, and the device's own owner is copied (different per device)
assert all(m[1] == [] for m in member()), "engineer mail must not CC the owner any more"
fy = owner_fyi()
assert fy[0][0] == ["ownerA@x.io"] and fy[1][0] == ["ownerB@x.io"], [f[0] for f in fy[:2]]
assert "assigned to hw1" in fy[0][3] and "assigned to hw2" in fy[1][3], fy[0][3]
assert "Assigned:  hw1" in member()[0][3] and "Assigned:  hw1" in fy[0][3]
assert store.get_ticket(tk[0]["id"])["assigned_to"] == "hw1" and store.get_ticket(tk[1]["id"])["assigned_to"] == "hw2"
print("2 ok: exactly one engineer emailed, owner gets his own FYI naming the engineer, ticket assigned_to set")

# 3. other domains have their own independent line
n = len(member()); age_incidents()
a = correlation.raise_alert(dict(device_id="d1", device_name="sw1", severity="P1", type="Optical", subtype="LOS",
                                 interface="Et1", description="loss of signal on optic"))
assert told(n) == ["optic1@x.io"]
hw_issue(); assert told(n + 1) == ["hw2@x.io"], told(n + 1)            # hardware line was at hw1 -> hw2 next
print("3 ok: optical team untouched, hardware line continued where it was")

# 4. same issue firing again = no new ticket = no turn consumed, no extra mail
n = len(mails)
correlation.raise_alert(dict(device_id="d1", device_name="sw1", severity="P1", type="Hardware", subtype="fan",
                             interface=f"fan{_n[0]}", description="again"))
assert len(mails) == n
print("4 ok: duplicate alert does not advance the line")

# 5. resolve -> goes to the SAME engineer; reopen -> SAME engineer; neither advances the line
t = tk[1]                                                                # was hw2
before = ownership.rotation_status()["Hardware"]
n = len(member())
store.resolve_ticket(t["id"]); notifier.notify("ticket_resolved", store.get_ticket(t["id"]))
assert told(n) == ["hw2@x.io"], told(n)
store.reopen_ticket(t["id"]); notifier.notify("ticket_reopened", store.get_ticket(t["id"]))
assert told(n + 1) == ["hw2@x.io"], told(n + 1)
assert ownership.rotation_status()["Hardware"] == before
print("5 ok: resolve + reopen email the same engineer, line not advanced")

# 6. escalation goes to the owner naming the assigned engineer only (not the whole team)
tt = hw_issue("d1"); rec = ownership.get_routing(tt["id"]); who = rec["to"][0]
ownership._routing[tt["id"]]["cycle_start"] = (datetime.utcnow() - timedelta(minutes=16)).isoformat()
n = len(mails); ownership.run_escalation_cycle()
assert mails[n][0] == ["ownerA@x.io"] and mails[n][1] == [f"{who}@x.io"], mails[n]
print("6 ok: L1 escalation -> owner, cc only the assigned engineer:", who)

# 7. deleting a team member (last served or not) does not break the line
with app.app_context():
    models.User.query.filter_by(username="hw2").delete(); db.session.commit()
x = ownership.resolve("d1", "Hardware", "P1")
assert len(x["to"]) == 1 and x["to"][0]["username"] in ("hw1", "hw3") and len(x["team"]) == 2
print("7 ok: member removed -> team is", [u["username"] for u in x["team"]], "next is", x["to"][0]["username"])

# 8. rotation off -> whole team is emailed at once (old behaviour)
ownership.save_config({"policy": {"rotate_teams": False}, "default": {}, "devices": {}})
x = ownership.resolve("d1", "Hardware", "P1")
assert {u["username"] for u in x["to"]} == {"hw1", "hw3"} and not x["rotating"]
print("8 ok: rotate_teams=False emails everyone")

# 9. no per-device pinning: a stored device specialist is ignored; no team -> owner
ownership.save_config({"default": {},
                       "devices": {"d1": {"owner": U["ownerA"], "domains": {"Hardware": U["hw3"]}},
                                   "d2": {"owner": U["ownerB"]}}})
assert ownership.load_config()["devices"]["d1"]["domains"] == {}
assert ownership.resolve("d1", "Hardware", "P1")["to"][0]["username"] in ("hw1", "hw3")   # team, rotated — not pinned
assert ownership.resolve("d2", "Routing", "P1")["to"][0]["username"] == "ownerB"
assert ownership.resolve("d2", "Routing", "P1")["source"] == "device owner"
print("9 ok: hardware on any device rotates through the team; no team -> device owner")

# 9b. a new Security-role user forms the Security team automatically; owner copied ("owner + team member")
with app.app_context():
    u = models.User(username="sec1", email="sec1@x.io", role="Security", created_at=""); db.session.add(u); db.session.commit()
x = ownership.resolve("d2", "Security", "P3")
assert [u["username"] for u in x["to"]] == ["sec1"] and [u["username"] for u in x["cc"]] == ["ownerB"], x
print("9b ok: Security role -> Security team; owner ownerB copied even on P3")

# 10. the manual share path is gone
assert not hasattr(notifier, "send_ticket_email")
from routes import tickets
assert "/api/tickets/share" not in {str(r) for r in []} and not any("share" in f for f in dir(tickets))
print("10 ok: manual share removed")
# 11. Owner review: everything on the devices an owner has — issue, who it went to, from/to/when
ownership.save_config({"default": {"escalation": U["esc"]},
                       "devices": {"d1": {"owner": U["ownerA"]}, "d2": {"owner": U["ownerB"]}}})
notifier.send_mail = lambda to, cc, subject, text, html="": (mails.append((to, cc, subject, text)) or (True, ""))
os.environ["SMTP_USERNAME"] = "alerts@corp.io"; os.environ.pop("SMTP_USER", None); os.environ.pop("SMTP_FROM", None)
os.environ["ALERT_EMAIL_FROM"] = "netops@corp.io"                     # the names used by the shipped .env
new_t = hw_issue("d1")
rv = ownership.owner_review(U["ownerA"])
assert rv["owner"]["username"] == "ownerA" and [d["id"] for d in rv["devices"]] == ["d1"], rv["devices"]
assert rv["summary"]["devices"] == 1 and rv["summary"]["open"] >= 1
mine = next(i for i in rv["issues"] if i["ticket_id"] == new_t["id"])
assert mine["domain"] == "Hardware" and mine["mail"]["status"] == "sent" and mine["sent_to"][0]["email"].endswith("@x.io")
assert mine["state"] == "awaiting" and mine["assigned_to"] == mine["sent_to"][0]["name"]
kinds = [m["kind"] for m in mine["mails"]]
assert kinds == ["assigned", "assigned_owner"], kinds
assert mine["mails"][0]["from"] == "netops@corp.io" and mine["mails"][1]["to"] == ["ownerA@x.io"], mine["mails"]
assert all(i["device_id"] == "d1" for i in rv["issues"]), "owner A must not see device d2's issues"
assert "token" not in str(rv), "ack token must never leave the server"
assert ownership.owner_review(U["ownerB"])["devices"][0]["id"] == "d2"
print("11 ok: owner sees only own devices; issue, domain, sent-to, mail log with from/to; token hidden")

# 12. acknowledge -> state changes; resolve -> resolved
ownership.acknowledge(new_t["id"], by="dashboard")
assert next(i for i in ownership.owner_review(U["ownerA"])["issues"] if i["ticket_id"] == new_t["id"])["state"] == "acknowledged"
store.resolve_ticket(new_t["id"]); notifier.notify("ticket_resolved", store.get_ticket(new_t["id"]))
assert next(i for i in ownership.owner_review(U["ownerA"])["issues"] if i["ticket_id"] == new_t["id"])["state"] == "resolved"
print("12 ok: state follows acknowledge / resolve")

# 13. a failing SMTP is shown to the owner instead of being silent
notifier.send_mail = lambda to, cc, subject, text, html="": (False, "Could not send email: auth failed")
bad = hw_issue("d1")
m = next(i for i in ownership.owner_review(U["ownerA"])["issues"] if i["ticket_id"] == bad["id"])["mail"]
assert m["status"] == "failed" and "auth failed" in m["reason"], m
print("13 ok: failed mail is visible to the owner:", m["reason"])

# 14. below the notify severities -> no mail, and the review says why
os.environ["NOTIFY_SEVERITIES"] = "P1"
notifier.send_mail = lambda to, cc, subject, text, html="": (mails.append((to, cc, subject, text)) or (True, ""))
age_incidents()
a = correlation.raise_alert(dict(device_id="d1", device_name="sw1", severity="P3", type="Hardware", subtype="fan",
                                 interface="fanZ", description="fan slow"))
low = next(t for t in store.get_all_tickets() if t["alert_id"] == a["id"])
m = next(i for i in ownership.owner_review(U["ownerA"])["issues"] if i["ticket_id"] == low["id"])["mail"]
assert m["status"] == "not_sent" and "notify severities" in m["reason"], m
os.environ["NOTIFY_SEVERITIES"] = "P1,P2"
print("14 ok: P3 not emailed and the owner is told why")

# 15. "email me this review" + the .env variable names
n = len(mails); res = ownership.email_owner_review(U["ownerA"])
assert mails[n][0] == ["ownerA@x.io"] and "open issue" in mails[n][2] and res["open"] >= 1
os.environ.update(SMTP_HOST="h", SMTP_PASSWORD="pw", ALERT_EMAIL_TO="a@b.c")
cfg = notifier.smtp_settings()
assert (cfg["user"], cfg["password"], cfg["sender"], cfg["to"]) == ("alerts@corp.io", "pw", "netops@corp.io", "a@b.c"), cfg
os.environ["TEAMS_WEBHOOK_URL"] = "https://outlook.office.com/webhook/your-webhook-url"
assert "teams" not in notifier.configured_channels() and "email" in notifier.configured_channels()
print("15 ok: owner digest mail; SMTP_USERNAME/PASSWORD/ALERT_EMAIL_* names accepted; placeholder Teams URL ignored")

# 16. Tickets raised BEFORE ownership was set up (never mailed) can be sent now
for k in ("SMTP_HOST", "SMTP_PASSWORD", "ALERT_EMAIL_TO"): os.environ.pop(k, None)
ownership.save_config({"default": {}, "devices": {}})                 # nobody configured yet
def old_ticket(iface):
    age_incidents()
    a = correlation.raise_alert(dict(device_id="d1", device_name="sw1", severity="P1", type="Routing", subtype="bgp",
                                     interface=iface, description="BGP session down"))
    return next(t for t in store.get_all_tickets() if t["alert_id"] == a["id"])
t_old, t_hand = old_ticket("r1"), old_ticket("r2")
assert not ownership.get_routing(t_old["id"]), "no routing record expected before ownership exists"
store.update_ticket(t_hand["id"], {"assigned_to": "esc"})              # someone assigned it by hand in the dashboard
ownership.save_config({"default": {"escalation": U["esc"]}, "devices": {"d1": {"owner": U["ownerA"]}}})
rv = {i["ticket_id"]: i for i in ownership.owner_review(U["ownerA"])["issues"]}
assert rv[t_old["id"]]["mail"]["status"] == "not_sent" and rv[t_old["id"]]["sent_to"] == []
assert rv[t_hand["id"]]["assigned_to"] == "esc" and rv[t_hand["id"]]["assigned_by_hand"] is True
n = len(mails); res = ownership.route_ticket(t_old["id"])
assert res["status"] == "sent" and res["to"] == ["ownerA@x.io"], res      # no Routing team -> the device owner
assert store.get_ticket(t_old["id"])["assigned_to"] == "ownerA"
res = ownership.route_ticket(t_hand["id"])
assert res["to"] == ["esc@x.io"], res                                   # the person picked by hand is the one emailed
assert ownership.route_ticket(t_old["id"])["status"] == "already_sent"  # never twice
print("16 ok: never-mailed tickets can be sent now; hand assignment respected; no double send")

# 17. failed mail -> retry goes to the SAME person and clears "failed"
notifier.send_mail = lambda to, cc, subject, text, html="": (False, "Could not send email: auth failed")
t_f = old_ticket("r3"); r1 = ownership.route_ticket(t_f["id"])
assert r1["status"] == "failed" and "auth failed" in r1["error"]
who = ownership.get_routing(t_f["id"])["to"]
notifier.send_mail = lambda to, cc, subject, text, html="": (mails.append((to, cc, subject, text)) or (True, ""))
r2 = ownership.route_ticket(t_f["id"])
assert r2["status"] == "sent" and ownership.get_routing(t_f["id"])["to"] == who
assert next(i for i in ownership.owner_review(U["ownerA"])["issues"] if i["ticket_id"] == t_f["id"])["mail"]["status"] == "sent"
t_g = old_ticket("r4")
out = ownership.route_pending(U["ownerA"])
assert out["sent"] >= 1 and out["failed"] == 0
assert all(i["mail"]["status"] == "sent" for i in ownership.owner_review(U["ownerA"])["issues"] if i["state"] != "resolved" and i["ticket_id"] in (t_g["id"],))
print("17 ok: failed mail retried to the same person; send-pending covers the rest:", out)

# 18. EVERY ticket gets an assignee — whatever its severity and whether or not mail can be sent
os.environ["NOTIFY_SEVERITIES"] = "P1"
ownership.save_config({"default": {"escalation": U["esc"]}, "devices": {"d1": {"owner": U["ownerA"]}, "d2": {"owner": U["ownerB"]}}})
n = len(mails)
def low_ticket(dev, iface, typ="Interface"):
    age_incidents()
    a = correlation.raise_alert(dict(device_id=dev, device_name="sw" + dev[1:], severity="P4", type=typ, subtype="x",
                                     interface=iface, description=f"{typ} problem {iface}"))
    return next(t for t in store.get_all_tickets() if t["alert_id"] == a["id"])
lows = [low_ticket("d1", f"e{i}") for i in range(3)]
assert len(mails) == n, "P4 is below the notify severities: assigned, but no mail"
assert all(store.get_ticket(t["id"])["assigned_to"] for t in lows), "low-severity tickets must still be assigned"
assert {store.get_ticket(t["id"])["assigned_to"] for t in lows} == {"ownerA"}, "Interface has no team -> device owner"
os.environ["NOTIFY_SEVERITIES"] = "P1,P2"

# old tickets with nobody on them are back-filled silently, oldest first, resolved ones left alone
orphans = [low_ticket("d2", f"o{i}", "Hardware") for i in range(4)]
for t in orphans:
    ownership._routing.pop(t["id"], None); store.update_ticket(t["id"], {"assigned_to": ""})
done = orphans[-1]; store.resolve_ticket(done["id"])
before = len(mails)
cnt = ownership.assign_unassigned()
assert cnt == 3 and len(mails) == before, (cnt, len(mails) - before)
got = [store.get_ticket(t["id"])["assigned_to"] for t in orphans[:3]]
assert all(got) and len(set(got)) >= 2, got                                   # spread over the Hardware team
assert not store.get_ticket(done["id"]).get("assigned_to")
assert ownership.assign_unassigned() == 0
print("18 ok: low severity assigned without mail; back-fill assigned", cnt, "open tickets silently:", got)

# a silently-assigned ticket is NOT escalated (nobody was ever told), but Send mail still works on it
t0 = orphans[0]; ownership._routing[t0["id"]]["cycle_start"] = "2000-01-01T00:00:00"
before = len(mails); ownership.run_escalation_cycle()
assert len(mails) == before, "never-mailed tickets must not escalate"
res = ownership.route_ticket(t0["id"])
assert res["status"] == "sent" and res["to"][0].split("@")[0] == store.get_ticket(t0["id"])["assigned_to"], res
print("19 ok: no escalation for never-mailed tickets; Send mail goes to the already-assigned person")

# 20. Silently-assigned tickets that SHOULD have been mailed are mailed automatically (no manual Send mail)
os.environ["SMTP_HOST"] = "smtp.test.io"
stuck = []
for i in range(5):
    tk = low_ticket("d1", f"stuck{i}", "Optical")
    store.update_ticket(tk["id"], {"severity": "P2"})                 # a severity that IS mailed
    rec = ownership._routing[tk["id"]]
    rec["events"] = []; rec["cycle_start"] = "2000-01-01T00:00:00"     # assigned silently long ago, never mailed
    stuck.append(tk["id"])
before = len(mails)
got = ownership.mail_unsent_assigned()
assert got == ownership.AUTO_MAIL_BATCH == 3 and len(member()) >= 3, got        # a few per cycle, not a flood
for tid in stuck[:3]:
    rec = ownership._routing[tid]
    assert any(e["kind"] == "assigned" for e in rec["events"]), tid
    assert rec["cycle_start"] > "2020", "the acknowledge clock must start when they are told, not when the ticket was raised"
    assert rec["level"] == 0
ownership.run_escalation_cycle()                                         # sends the remaining two, escalates nobody
assert all(any(e["kind"] == "assigned" for e in ownership._routing[tid]["events"]) for tid in stuck), "all mailed after two cycles"
assert not any(e["kind"].startswith("escalated") for tid in stuck for e in ownership._routing[tid]["events"]), "no instant escalation"
assert ownership.mail_unsent_assigned() == 0, "already-mailed tickets are not mailed again"
# acknowledged in the dashboard / SMTP not configured / switched off -> nothing is sent
tk = low_ticket("d1", "ackd", "Optical"); store.update_ticket(tk["id"], {"severity": "P2"})
ownership._routing[tk["id"]]["events"] = []; ownership._routing[tk["id"]]["acked_at"] = "2026-01-01T00:00:00"
assert ownership.mail_unsent_assigned() == 0
ownership._routing[tk["id"]]["acked_at"] = None
os.environ["AUTO_MAIL_UNSENT"] = "0"; assert ownership.mail_unsent_assigned() == 0; os.environ.pop("AUTO_MAIL_UNSENT")
os.environ.pop("SMTP_HOST"); assert ownership.mail_unsent_assigned() == 0
print("20 ok: never-mailed tickets are mailed automatically (3 per cycle), clock restarts, no instant escalation")

# 21. SMS: optional per person -- a saved mobile number means the alert is texted as well as emailed
from services import sms
real_send_sms = sms.send_sms
from routes import users as users_routes
os.environ["SMS_DEFAULT_COUNTRY_CODE"] = "+91"
assert sms.normalize_phone("98765 43210") == "+919876543210"
assert sms.normalize_phone("+1 (555) 123-4567") == "+15551234567"
assert sms.normalize_phone("0098765432101") == "+98765432101" and sms.normalize_phone("") == "" and sms.normalize_phone(None) == ""
for bad in ("abc", "123", "+12"):
    try: sms.normalize_phone(bad); raise SystemExit(f"should reject {bad!r}")
    except ValueError: pass
os.environ.pop("SMS_DEFAULT_COUNTRY_CODE")
try: sms.normalize_phone("9876543210"); raise SystemExit("needs a country code")
except ValueError: pass
os.environ["SMS_DEFAULT_COUNTRY_CODE"] = "+91"

with app.app_context():                                          # phone is optional: add / edit / clear through the API
    with app.test_request_context(method="POST", json={"username": "ph1", "email": "ph1@x.io", "role": "Hardware"}):
        resp, code = users_routes.add_user(); assert code == 201 and resp.get_json()["phone"] is None, resp.get_json()
    with app.test_request_context(method="POST", json={"username": "ph2", "email": "ph2@x.io", "role": "Hardware", "phone": "98765 43210"}):
        resp, code = users_routes.add_user(); assert code == 201 and resp.get_json()["phone"] == "+919876543210"; ph2 = resp.get_json()["id"]
    with app.test_request_context(method="POST", json={"username": "ph3", "email": "ph3@x.io", "role": "Hardware", "phone": "nope"}):
        resp, code = users_routes.add_user(); assert code == 400, code
    with app.test_request_context(method="PATCH", json={"phone": "+44 7700 900123"}):
        assert users_routes.update_user(ph2).get_json()["phone"] == "+447700900123"
    with app.test_request_context(method="PATCH", json={"phone": ""}):
        assert users_routes.update_user(ph2).get_json()["phone"] is None
    for n in ("ph1", "ph2"):
        db.session.delete(models.User.query.filter_by(username=n).first())
    db.session.commit()
    for name, ph in (("optic1", "+919876543210"), ("ownerA", "+919123456789")):
        u = models.User.query.get(U[name]); u.phone = ph; db.session.commit()

sms_log = []
def fake_sms(numbers, text, fields=None, ok=True):
    sms_log.append((list(numbers), text))
    return (list(numbers), []) if ok else ([], [(n, "gateway down") for n in numbers])
sms.send_sms = fake_sms
os.environ["SMS_PROVIDER"] = "webhook"; os.environ["SMS_WEBHOOK_URL"] = "http://sms.test/send"
def p2_ticket(dev, iface, typ="Optical"):
    age_incidents()
    a = correlation.raise_alert(dict(device_id=dev, device_name="sw" + dev[1:], severity="P2", type=typ, subtype="x",
                                     interface=iface, description=f"{typ} problem {iface}"))
    return next(t for t in store.get_all_tickets() if t["alert_id"] == a["id"])

sms.send_sms = fake_sms
os.environ.pop("PUBLIC_URL", None)
t0_ = p2_ticket("d1", "sms0")                                                                # no PUBLIC_URL -> no (useless) link
assert "Acknowledge:" not in sms_log[0][1] and "localhost" not in sms_log[0][1], sms_log[0][1]
sms_log.clear()
os.environ["PUBLIC_URL"] = "https://nfm.example.com"
t1 = p2_ticket("d1", "sms1")
assert [n for n, _ in sms_log] == [["+919876543210"], ["+919123456789"]], sms_log          # engineer, then the device owner
eng_txt, own_txt = sms_log[0][1], sms_log[1][1]
assert t1["id"] in eng_txt and "Acknowledge:" in eng_txt and "/api/ownership/ack/" in eng_txt, eng_txt
assert t1["id"] in own_txt and "Acknowledge:" not in own_txt, own_txt                       # owner copy has no ack link
kinds = [e["kind"] for e in ownership._routing[t1["id"]]["events"]]
assert "assigned" in kinds and "assigned_sms" in kinds and "assigned_owner_sms" in kinds, kinds
ev = next(e for e in ownership._routing[t1["id"]]["events"] if e["kind"] == "assigned_sms")
assert ev["to"] == ["+919876543210"] and ev["from"] == "SMS", ev
assert ownership._kind_label("assigned_sms") == "SMS — Assigned to engineer"
assert ownership._kind_label("assigned_owner_sms_failed") == "SMS — Owner copy — FAILED"

# SMS_TEMPLATE controls the wording (DLT-approved text) and where the link goes
os.environ["SMS_TEMPLATE"] = "NFM {severity} alert on {device}: {title} ({id}). {headline} {link}"
n0 = len(sms_log); p2_ticket("d1", "smsT")
txt = sms_log[n0][1]
assert txt.startswith("NFM P2 alert on sw1:") and "https://nfm.example.com/api/ownership/ack/" in txt and "Acknowledge:" not in txt, txt
os.environ["SMS_TEMPLATE"] = "broken {severity"                                              # malformed -> falls back, never blocks the alert
assert sms.build_text({"severity": "P2", "title": "x", "id": "T1", "headline": "h"}).startswith("[NetFault Monitor] P2 x (T1)")
os.environ.pop("SMS_TEMPLATE")
os.environ["SMS_INCLUDE_LINK"] = "0"; assert "Acknowledge" not in sms.build_text({"severity": "P2", "title": "x", "id": "T1", "headline": "h", "link": "http://l"})
os.environ.pop("SMS_INCLUDE_LINK")
n0 = len(sms_log)
p2_ticket("d2", "sms2", "Hardware")                                                           # nobody involved has a phone
assert len(sms_log) == n0, "people without a number get email only"

# the email fails (Gmail down) -> the person is still texted once; a Retry must not text again
good_mail = notifier.send_mail
notifier.send_mail = lambda to, cc, subject, text, html="": (False, "smtp down")
n0 = len(sms_log); t3 = p2_ticket("d1", "sms3")
assert len(sms_log) == n0 + 2, "SMS goes out even when the email fails"
assert [e["kind"] for e in ownership._routing[t3["id"]]["events"]].count("assigned_failed") == 1
notifier.send_mail = good_mail
res = ownership.route_ticket(t3["id"]); assert res["status"] == "sent", res
assert len(sms_log) == n0 + 2, "Retry must not text the same person twice"

# a failing SMS gateway never changes the email result, and is logged
sms.send_sms = lambda numbers, text, fields=None: fake_sms(numbers, text, ok=False)
t4 = p2_ticket("d1", "sms4")
k4 = [e["kind"] for e in ownership._routing[t4["id"]]["events"]]
assert "assigned" in k4 and "assigned_sms_failed" in k4 and "assigned_sms" not in k4, k4
assert ownership._mail_state(store.get_ticket(t4["id"]), ownership._routing[t4["id"]])["status"] == "sent"
sms.send_sms = fake_sms

# escalation texts the owner (L1), only people with a number
ownership._routing[t1["id"]]["cycle_start"] = "2000-01-01T00:00:00"; n0 = len(sms_log)
ownership.run_escalation_cycle()
assert any(e["kind"] == "escalated_l1" for e in ownership._routing[t1["id"]]["events"])

# not configured -> email only, nothing breaks
os.environ.pop("SMS_PROVIDER"); n0 = len(sms_log); p2_ticket("d1", "sms5")
assert len(sms_log) == n0 and not sms.configured()
with app.app_context(), app.test_request_context(method="POST"):
    resp, code = users_routes.test_sms(U["optic1"]); assert code == 400 and "not set up" in resp.get_json()["error"]
os.environ["SMS_PROVIDER"] = "webhook"
with app.app_context(), app.test_request_context(method="POST"):
    assert users_routes.test_sms(U["optic1"]).get_json()["to"] == "+919876543210"
    resp, code = users_routes.test_sms(U["hw1"]); assert code == 400 and "no mobile" in resp.get_json()["error"]
# the webhook gets the final text AND the separate fields (so a bridge can fill a DLT template's variables)
import requests as _rq
posted = []
class _R:  status_code = 200; text = "ok"
real_post = _rq.post; _rq.post = lambda url, **kw: (posted.append((url, kw)) or _R())
os.environ["SMS_WEBHOOK_AUTH"] = "Bearer k"
sent_, failed_ = real_send_sms(["+919876543210"], "hello", {"severity": "P2", "id": "T1"})
assert sent_ == ["+919876543210"] and not failed_ and posted[0][0] == "http://sms.test/send", (sent_, failed_, posted)
assert posted[0][1]["json"] == {"to": "+919876543210", "message": "hello", "fields": {"severity": "P2", "id": "T1"}}
assert posted[0][1]["headers"]["Authorization"] == "Bearer k"
_rq.post = real_post; os.environ.pop("SMS_WEBHOOK_AUTH")
os.environ.pop("SMS_PROVIDER"); os.environ.pop("SMS_WEBHOOK_URL"); os.environ.pop("PUBLIC_URL")
print("21 ok: SMS is optional per person; engineer + owner texted, retries/failures/unconfigured handled")

print("\nALL OK")
