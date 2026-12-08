"""
Alerts routes — /api/alerts (store.py backed). Alerts are the "raw" events
the collectors (SNMP trap, gNMI/SNMP poll, health check) raise; each one
that opens a new incident also gets a ticket via services/correlation.py.
"""
from flask import Blueprint, jsonify, request
import store
from services.correlation import raise_alert
from services import correlation
from services import advice
from services import access

bp = Blueprint("alerts", __name__, url_prefix="/api/alerts")


@bp.get("")
def list_alerts():
    include_resolved = request.args.get("include_resolved", "false").lower() == "true"
    out = []
    if not include_resolved:
        correlation.ensure_tickets()      # no active alarm without an open ticket
    for a in access.filter_alerts(store.get_all_alerts(include_resolved=include_resolved)):   # own team only
        device = store.get_device(a.get("device_id")) or store.get_device_by_name(a.get("device_name"))
        ticket = store.ticket_for_alert(a)      # via the alarm's incident, not just alert_id
        out.append({**a, "advice": advice.describe(a, device),
                    "ticket_id": ticket["id"] if ticket else None,
                    "occurrences": (ticket or {}).get("occurrences", 1),
                    "reopen_count": (ticket or {}).get("reopen_count", 0)})
    return jsonify(out)


@bp.post("")
def create_alert():
    """Manual/test alert injection — goes through the same
    threshold -> ticket -> notify pipeline as every other collector."""
    data = request.get_json(force=True)
    for field in ("device_id", "device_name", "severity", "type", "description"):
        if field not in data:
            return jsonify({"error": f"{field} is required"}), 400
    alert = raise_alert(data)
    if alert.get("suppressed"):
        # Accepted but intentionally not raised (see services/alert_policy.py).
        return jsonify({"suppressed": True, "reason": alert.get("suppressed_reason"),
                        "message": "Alert type is suppressed by the alert policy; no alarm or ticket was created."}), 202
    return jsonify(alert), 201


@bp.patch("/<alert_id>/resolve")
def resolve_alert(alert_id):
    alert = store.get_alert(alert_id)
    if not alert or not access.can_see_alert(alert):
        return jsonify({"error": "alert not found"}), 404
    store.resolve_alert(alert_id)
    return jsonify(store.get_alert(alert_id))


@bp.patch("/<alert_id>/status")
def update_alert_status(alert_id):
    alert = store.get_alert(alert_id)
    if not alert or not access.can_see_alert(alert):
        return jsonify({"error": "alert not found"}), 404
    data = request.get_json(force=True)
    status = data.get("status")
    if not status:
        return jsonify({"error": "status is required"}), 400
    store.update_alert_status(alert_id, status)
    return jsonify(store.get_alert(alert_id))
