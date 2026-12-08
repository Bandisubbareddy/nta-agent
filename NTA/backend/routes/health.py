"""
Health routes — /api/health. Minimal aggregate view of the same store.py
state everything else reads, for the dashboard's top-line health summary.
The actual per-metric checking (CPU/mem/bandwidth/errors/BGP/OSPF/latency)
lives in services/health.py's run_health_cycle(), scheduled from app.py.
"""
from flask import Blueprint, jsonify
import store
from services import access

bp = Blueprint("health", __name__, url_prefix="/api/health")


@bp.get("")
def health():
    devices = store.get_all_devices()
    alerts = access.filter_alerts(store.get_all_alerts())        # counts only what this team may see
    tickets = access.filter_tickets(store.get_all_tickets())
    return jsonify({
        "devices_total":    len(devices),
        "devices_up":       sum(1 for d in devices if d.get("status") == "up"),
        "devices_down":     sum(1 for d in devices if d.get("status") == "down"),
        "devices_unknown":  sum(1 for d in devices if d.get("status") not in ("up", "down")),
        "open_alerts":      len(alerts),
        "p1_alerts":        sum(1 for a in alerts if a.get("severity") == "P1"),
        "open_tickets":     sum(1 for t in tickets if t["status"] != "resolved"),
    })
