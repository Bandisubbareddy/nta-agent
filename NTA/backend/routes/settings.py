"""
Settings routes — /api/settings

GET   /api/settings   current runtime settings
PATCH /api/settings   {"reopen_window_seconds": 900, ...} (validated, persisted)
"""
from flask import Blueprint, jsonify, request
from services import settings

bp = Blueprint("settings", __name__, url_prefix="/api/settings")


@bp.get("")
def get_settings():
    return jsonify(settings.get_all())


@bp.patch("")
def patch_settings():
    data = request.get_json(force=True, silent=True) or {}
    updated, err = settings.update(data)
    if err:
        return jsonify({"error": err}), 400
    if "suppressed_alert_types" in data:
        # A tightened policy applies to tickets that are already open, too.
        from services import correlation
        correlation.purge_suppressed()
    return jsonify(updated)
