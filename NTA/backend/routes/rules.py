from flask import Blueprint, jsonify, request
from services import rules as rule_engine

bp = Blueprint("rules", __name__, url_prefix="/api/rules")


@bp.get("/")
def list_rules():
    return jsonify(rule_engine.get_all_rules())


@bp.patch("/<rule_id>")
def update_rule(rule_id):
    data = request.json or {}
    if "threshold" not in data:
        return jsonify({"error": "Missing 'threshold'"}), 400
    try:
        updated = rule_engine.update_rule_threshold(rule_id, float(data["threshold"]))
    except (TypeError, ValueError):
        return jsonify({"error": "'threshold' must be a number"}), 400
    if not updated:
        return jsonify({"error": "Rule not found"}), 404
    return jsonify(updated)
