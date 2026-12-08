from flask import Blueprint, jsonify, request
import store
from services import topology

bp = Blueprint("topology", __name__, url_prefix="/api/topology")


def _payload():
    """LLDP-discovered edges + manually drawn links, plus why discovery found
    nothing on a given device (if it didn't)."""
    t = store.get_topology()
    manual = topology.get_manual_links()
    return {
        "edges": list(t["edges"]) + manual,
        "manual_links": manual,
        "last_discovered_at": t["last_discovered_at"],
        "report": topology.get_report(),
    }


@bp.get("/")
def get_topology():
    """Real device adjacency: LLDP-discovered + manual links.
    {"edges": [...], "manual_links": [...], "last_discovered_at": "...", "report": {...}}"""
    return jsonify(_payload())


@bp.post("/discover")
def trigger_discovery():
    """Run an LLDP discovery cycle synchronously and return the result.
    Useful for demos/testing without waiting for the scheduled interval."""
    edges = topology.run_discovery_cycle()
    return jsonify(_payload()), 200 if edges is not None else 500


@bp.post("/links")
def add_link():
    """Draw a link by hand — for devices that don't run LLDP."""
    d = request.get_json(force=True) or {}
    try:
        link = topology.add_manual_link(d.get("a_device_id", ""), d.get("b_device_id", ""),
                                        d.get("a_iface", ""), d.get("b_iface", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(link), 201


@bp.delete("/links/<link_id>")
def delete_link(link_id):
    if not topology.delete_manual_link(link_id):
        return jsonify({"error": "Link not found"}), 404
    return jsonify({"success": True})
