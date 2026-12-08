from flask import Blueprint, jsonify, request
import store
from services import access

bp = Blueprint("incidents", __name__, url_prefix="/api/incidents")


@bp.get("/")
def list_incidents():
    include_resolved = request.args.get("include_resolved", "false").lower() == "true"
    return jsonify(access.filter_incidents(store.get_all_incidents(include_resolved=include_resolved)))


@bp.get("/<incident_id>")
def get_incident(incident_id):
    inc = store.get_incident(incident_id)
    if not inc or not access.can_see_incident(inc):
        return jsonify({"error": "Incident not found"}), 404
    alerts = [store.get_alert(a) for a in inc["alert_ids"]]
    return jsonify({**inc, "alerts": access.filter_alerts([a for a in alerts if a])})
