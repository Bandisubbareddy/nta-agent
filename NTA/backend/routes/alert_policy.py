"""
Alert policy routes — /api/alert-policy

GET  /api/alert-policy         active rules + what has been dropped (counts per device/type)
POST /api/alert-policy/purge   close open tickets/alarms that the current policy forbids

The rules themselves are edited through PATCH /api/settings
({"suppressed_alert_types": "*Session Down*,SSH Unreachable*"}).
"""
from flask import Blueprint, jsonify

from services import alert_policy, correlation

bp = Blueprint("alert_policy", __name__, url_prefix="/api/alert-policy")


@bp.get("")
def get_policy():
    return jsonify(alert_policy.stats())


@bp.post("/purge")
def purge():
    return jsonify(correlation.purge_suppressed())
