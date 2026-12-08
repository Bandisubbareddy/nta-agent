"""One ticket per alarm: what the alarm list shows is what the Tickets tab shows."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
from flask import Flask
import store
from services import correlation, notifier, settings

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
store.init_db(app)
notifier.notify = lambda ev, t: None

MODE = {"per_alarm": True}
_real_get = settings.get
settings.get = lambda k: MODE["per_alarm"] if k == "ticket_per_alarm" else _real_get(k)


def alarm(t, iface, dev="d1", name="sw1"):
    return correlation.raise_alert(dict(device_id=dev, device_name=name, severity="P2", type=t,
                                        subtype=t, interface=iface, description=t))


def open_tickets():
    return [t for t in store.get_all_tickets() if t["status"] != "resolved"]


# 1. per-alarm mode: three different alarms on one device -> three tickets, each its own
a = [alarm("Interface Down", "Gi0/1"), alarm("High CPU", ""), alarm("BGP Peer Down", "")]
assert len(open_tickets()) == 3, len(open_tickets())
assert all(store.ticket_for_alert(x)["alert_id"] == x["id"] for x in a)
print("1 ok: every alarm has its own ticket")

# 2. the same alarm raised again does not create a second ticket
alarm("Interface Down", "Gi0/1")
assert len(open_tickets()) == 3
print("2 ok: repeats still de-duplicate")

# 3. alarms grouped earlier get split into their own tickets, idempotently
MODE["per_alarm"] = False
b = [alarm("Memory High", ""), alarm("Packet Loss", "")]
assert len(open_tickets()) == 3, "grouped mode must not add tickets"
MODE["per_alarm"] = True
assert correlation.ensure_tickets() == 2
assert len(open_tickets()) == 5
assert correlation.ensure_tickets() == 0
assert all(store.ticket_for_alert(x)["alert_id"] == x["id"] for x in b)
print("3 ok: shared tickets split, repair is idempotent")
print("ALL OK (3 checks)")
