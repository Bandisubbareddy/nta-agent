"""
OSPF configuration routes — /api/ospf

    GET  /api/ospf/<device_id>/status      live OSPF neighbors
    POST /api/ospf/<device_id>/preview     validate + show exact commands (sends nothing)
    POST /api/ospf/<device_id>/apply       push config (needs confirm + preview hash)
    POST /api/ospf/<device_id>/rollback    undo a previous apply (needs confirm)
    GET  /api/ospf/audit                   change history (optional ?device_id=)
"""
from flask import Blueprint, jsonify, request, current_app

import store
from services import ospf_config as oc
from services.ssh import run_command, get_ospf_neighbor_command

bp = Blueprint("ospf", __name__, url_prefix="/api/ospf")


def _device_or_404(device_id):
    device = store.get_device(device_id)
    if not device:
        return None, (jsonify({"error": "device not found"}), 404)
    if not device.get("ssh_user"):
        return None, (jsonify({"error": "device has no SSH credentials"}), 400)
    return device, None


@bp.get("/<device_id>/status")
def status(device_id):
    device, err = _device_or_404(device_id)
    if err:
        return err
    cmd = get_ospf_neighbor_command(device)
    try:
        out = run_command(device, cmd)
    except Exception as e:
        return jsonify({"error": f"could not read OSPF state: {e}"}), 502
    nbrs = oc.parse_ospf_neighbors(out)
    return jsonify({"command": cmd, "output": out, "neighbors": nbrs,
                    "not_full": [n for n in nbrs if not n["state"].lower().startswith("full")]})


@bp.post("/<device_id>/preview")
def preview(device_id):
    device, err = _device_or_404(device_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(oc.preview(device, data.get("config") or {}, bool(data.get("force"))))
    except oc.OspfConfigError as e:
        return jsonify({"error": str(e)}), 400


@bp.post("/<device_id>/apply")
def apply(device_id):
    device, err = _device_or_404(device_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify({"error": "confirm must be true — preview the change and confirm it first"}), 400
    if not data.get("hash"):
        return jsonify({"error": "hash from the preview is required"}), 400
    try:
        result = oc.apply(
            device, data.get("config") or {}, data["hash"],
            force=bool(data.get("force")),
            verify_wait=int(data.get("verify_wait", 10)),
            user=str(data.get("user", "")),
        )
    except oc.OspfConfigError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"apply failed: {e}"}), 502

    audit = store.add_audit(result.pop("audit"))
    result["audit_id"] = audit["id"]
    try:
        current_app.config["broadcast"]("ospf:applied", {
            "deviceId": device_id, "device": device["name"], "status": result["status"]})
    except Exception:
        pass
    return jsonify(result), (200 if result["status"] != "failed" else 422)


@bp.post("/<device_id>/rollback")
def rollback(device_id):
    device, err = _device_or_404(device_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify({"error": "confirm must be true"}), 400
    entry = store.get_audit_entry(str(data.get("audit_id", "")))
    if not entry or entry.get("device_id") != device_id or entry.get("kind") != "ospf_config":
        return jsonify({"error": "audit entry not found for this device"}), 404
    if entry.get("rolled_back"):
        return jsonify({"error": "this change was already rolled back"}), 409
    try:
        result = oc.rollback(device, entry["rollback_commands"])
    except Exception as e:
        return jsonify({"error": f"rollback failed: {e}"}), 502
    entry["rolled_back"] = True
    store.add_audit({"kind": "ospf_rollback", "device_id": device_id, "device": device["name"],
                     "status": "ok", "commands": entry["rollback_commands"], "of": entry["id"]})
    return jsonify(result)


@bp.get("/audit")
def audit():
    return jsonify(store.get_audit(request.args.get("device_id")))
