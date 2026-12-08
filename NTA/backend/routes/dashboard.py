from flask import Blueprint, render_template, jsonify, current_app

bp = Blueprint("dashboard", __name__)


@bp.get("/")
def dashboard():
    return render_template("dashboard.html")


@bp.get("/tickets")
def tickets_page():
    return render_template("tickets.html")


@bp.get("/api/config")
def frontend_config():
    """Small, non-secret config the frontend JS needs (Grafana embed URL)."""
    return jsonify({
        "grafana_dashboard_url": current_app.config.get("GRAFANA_DASHBOARD_URL", ""),
    })
