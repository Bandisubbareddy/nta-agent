from flask import Blueprint, jsonify, request
import store
from services import optical

bp = Blueprint("optical", __name__, url_prefix="/api/optical")


@bp.get("/")
def get_state():
    """Optical health per interface + latest OTDR results + thresholds."""
    return jsonify(optical.get_state())


@bp.post("/poll")
def poll_now():
    """Run an optical (DOM) poll on every device right now."""
    optical.run_optical_cycle()
    return jsonify(optical.get_state())


@bp.post("/otdr")
def add_otdr():
    """Ingest an OTDR result (webhook from an OTDR system, a script, or the UI form).
    Body: {device_id|device_name, interface, fibre_id?, length_km, expected_length_km?,
           total_loss_db?, wavelength_nm?, tested_at?, reference?, source?,
           events: [{type, distance_km, loss_db?, reflectance_db?}]}"""
    try:
        res = optical.add_otdr_result(request.get_json(force=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(res), 201


@bp.delete("/otdr/<rid>")
def delete_otdr(rid):
    if not optical.delete_otdr_result(rid):
        return jsonify({"error": "Result not found"}), 404
    return jsonify({"success": True})


@bp.post("/simulate")
def simulate():
    """TEST TOOL: inject an optic reading (raises real alerts/tickets when out of range).
    Body: {device_id, interface, rx?, tx?, temp?}"""
    d = request.get_json(force=True) or {}
    device = store.get_device(d.get("device_id", ""))
    if not device or not d.get("interface"):
        return jsonify({"error": "device_id and interface are required"}), 400

    def num(k):
        v = d.get(k)
        return None if v in (None, "") else float(v)

    try:
        optical.ingest_reading(device, d["interface"], num("rx"), num("tx"), num("temp"), simulated=True)
    except ValueError:
        return jsonify({"error": "rx / tx / temp must be numbers"}), 400
    return jsonify(optical.get_state())


@bp.get("/<device_id>/raw")
def raw(device_id):
    """Raw optics command output from the device — for checking/adjusting the parser."""
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "Device not found"}), 404
    try:
        return jsonify({"device": device["name"], "output": optical.raw_output(device, request.args.get("iface"))})
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@bp.get("/<device_id>/diagnose")
def diagnose(device_id):
    """Probable cause for one optical interface (uses both ends of the link + OTDR)."""
    device = store.get_device(device_id)
    iface = request.args.get("iface", "").strip()
    if not device:
        return jsonify({"error": "Device not found"}), 404
    if not iface:
        return jsonify({"error": "iface is required"}), 400
    return jsonify(optical.diagnose(device, iface))
