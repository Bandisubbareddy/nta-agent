"""Every active alarm must sit under an OPEN ticket the operator can see."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
from flask import Flask
import store
from services import correlation, notifier
from services import settings

# These checks describe GROUPED mode (related alarms share one ticket), so pin it here.
_real_settings_get = settings.get
settings.get = lambda k: False if k == "ticket_per_alarm" else _real_settings_get(k)

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)
notifier.notify = lambda ev, t: None


def shut(iface, sev="P1", dev="d1", name="sw1"):
    return correlation.raise_alert(dict(
        device_id=dev, device_name=name, severity=sev, type="Link Down",
        subtype=f"Link Down: {iface}", interface=iface,
        description=f"Interface {iface} administratively shut down on {name}"))


def open_tickets():
    return [t for t in store.get_all_tickets() if t["status"] != "resolved"]


# 1. two shutdowns on one device -> one ticket, and the ticket lists BOTH alarms
a1, a2 = shut("Gi0/1"), shut("Gi0/2")
assert len(store.get_all_tickets()) == 1
t = store.enrich_ticket(store.get_all_tickets()[0])
assert t["alert_count"] == 2 and {x["interface"] for x in t["alerts"]} == {"Gi0/1", "Gi0/2"}, t["alerts"]
assert store.ticket_for_alert(a2)["id"] == t["id"], "correlated alarm must resolve to its ticket"
print("1 ok: grouped alarms are visible on the ticket; correlated alarm links to it")

# 2. severity of a joined alarm lifts the ticket
shut("Gi0/3", sev="P1")
assert store.get_all_tickets()[0]["severity"] == "P1"
print("2 ok: ticket severity follows its worst alarm")

# 3. resolving the ticket closes the WHOLE incident, then a new shutdown opens a NEW ticket
store.resolve_ticket(t["id"])
assert all(a["status"] == "resolved" for a in store.get_all_alerts(include_resolved=True)), "all grouped alarms resolved"
assert all(i["status"] == "resolved" for i in store.get_all_incidents(include_resolved=True))
a4 = shut("Gi0/9")
assert len(open_tickets()) == 1 and store.ticket_for_alert(a4)["status"] == "open", "new shutdown must get an open ticket"
assert store.ticket_for_alert(a4)["id"] != t["id"]
print("3 ok: after resolve, a new shutdown gets its own open ticket")

# 4. legacy stranded state (incident open, ticket resolved, alarm active) is repaired
for tk in open_tickets():
    store.update_ticket(tk["id"], {"status": "resolved", "resolved_at": "2026-01-01T00:00:00"})  # old behaviour: ticket only
assert not open_tickets() and store.get_all_alerts(), "setup: active alarm with only a resolved ticket"
assert correlation.ensure_tickets() >= 1
assert len(open_tickets()) == 1 and store.ticket_for_alert(store.get_all_alerts()[0])["status"] != "resolved"
assert correlation.ensure_tickets() == 0, "idempotent"
print("4 ok: stranded alarms are repaired and repair is idempotent")

# 5. a different device still gets its own ticket
shut("Gi0/1", dev="d2", name="sw2")
assert len(open_tickets()) == 2
print("5 ok: different device -> its own ticket")
print("ALL TICKET-PIPELINE TESTS PASSED")
