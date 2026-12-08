from flask import Blueprint, jsonify, request, Response
import html
import store
from services import ownership, access

bp = Blueprint("ownership", __name__, url_prefix="/api/ownership")


def _person(u):
    return None if not u else {"id": u["id"], "username": u["username"], "email": u["email"], "phone": u.get("phone") or "", "role": u["role"]}


@bp.get("/")
def get_all():
    cfg = ownership.load_config()
    return jsonify({
        **cfg,
        "domains": ownership.DOMAINS,
        "users": list(ownership._users().values()),
        "devices_list": [{"id": d["id"], "name": d["name"], "ip": d["ip"]} for d in store.get_all_devices()],
        "public_url": ownership._public_url(),
        "next_in_line": ownership.rotation_status(),     # domain -> user id who gets the next ticket
    })


@bp.put("/")
def save():
    try:
        cfg = ownership.save_config(request.get_json(force=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(cfg)


@bp.post("/preview")
def preview():
    d = request.get_json(force=True) or {}
    dom, sev = d.get("domain", "Other"), d.get("severity", "P2")
    if dom not in ownership.DOMAINS or sev not in ownership.SEVERITIES:
        return jsonify({"error": "Unknown domain or severity"}), 400
    r = ownership.resolve(d.get("device_id", ""), dom, sev)
    return jsonify({"to": [_person(u) for u in r["to"]], "cc": [_person(u) for u in r["cc"]],
                    "team": [_person(u) for u in r["team"]], "rotating": r["rotating"],
                    "owner": _person(r["owner"]), "escalation": _person(r["escalation"]),
                    "source": r["source"], "sla_minutes": r["sla_minutes"], "sla2_minutes": r["sla2_minutes"],
                    "escalate_to_owner": r["escalate_to_owner"]})


@bp.post("/test")
def test_mail():
    d = request.get_json(force=True) or {}
    try:
        res = ownership.send_test(d.get("device_id", ""), d.get("domain", "Other"), d.get("severity", "P2"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"success": True, **res})


@bp.get("/routing")
def routing():
    """Mail / assignment history. A team only sees the rows of its own tickets."""
    rows = ownership.list_routing(limit=500)
    if access.is_restricted():
        rows = [r for r in rows if access.can_see_ticket(store.get_ticket(r.get("ticket_id") or ""))]
    return jsonify(rows[:25])


@bp.get("/owners")
def owners():
    """People who own at least one device, with how many issues are open on them."""
    return jsonify(ownership.owners_summary())


@bp.get("/review/<int:owner_id>")
def owner_review(owner_id):
    """Owner's page: their devices, every issue found, who it was sent to, mail log."""
    try:
        return jsonify(ownership.owner_review(owner_id))
    except ValueError as e:
        return jsonify({"error": str(e)}), 404


@bp.post("/review/<int:owner_id>/email")
def owner_review_email(owner_id):
    """Email the owner a snapshot of open issues on their devices."""
    try:
        return jsonify({"success": True, **ownership.email_owner_review(owner_id)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502


@bp.post("/tickets/<ticket_id>/send")
def send_ticket_mail(ticket_id):
    """Assign + email one ticket that was never mailed, or retry a failed mail."""
    if not access.can_see_ticket(store.get_ticket(ticket_id)):
        return jsonify({"error": "Ticket not found"}), 404
    try:
        return jsonify({"success": True, **ownership.route_ticket(ticket_id)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@bp.post("/review/<int:owner_id>/send-pending")
def send_pending(owner_id):
    try:
        return jsonify({"success": True, **ownership.route_pending(owner_id)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 404


@bp.post("/tickets/<ticket_id>/ack")
def ack_from_dashboard(ticket_id):
    if not access.can_see_ticket(store.get_ticket(ticket_id)):
        return jsonify({"error": "Ticket not found"}), 404
    ok, msg = ownership.acknowledge(ticket_id, by=(request.get_json(silent=True) or {}).get("by", "dashboard"))
    return (jsonify({"success": True}), 200) if ok else (jsonify({"error": msg}), 404)


@bp.get("/ack/<ticket_id>")
def ack_link(ticket_id):
    """The one-click link inside the notification email."""
    ok, msg = ownership.ack_by_token(ticket_id, request.args.get("t", ""))
    color = "#1E8E3E" if ok else "#D93025"
    page = (f"<html><head><title>Acknowledge</title><meta name='viewport' content='width=device-width,initial-scale=1'></head>"
            f"<body style='font-family:Segoe UI,Arial,sans-serif;background:#f8f9fa;display:grid;place-items:center;height:100vh;margin:0'>"
            f"<div style='background:#fff;border-radius:12px;padding:32px 40px;box-shadow:0 2px 12px rgba(0,0,0,.1);max-width:440px;text-align:center'>"
            f"<div style='font-size:42px;color:{color}'>{'✔' if ok else '✖'}</div>"
            f"<h2 style='margin:8px 0'>{html.escape(ticket_id)}</h2><p>{html.escape(msg)}</p></div></body></html>")
    return Response(page, status=200 if ok else 400, mimetype="text/html")
