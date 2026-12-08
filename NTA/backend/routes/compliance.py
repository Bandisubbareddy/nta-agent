"""
Compliance routes — /api/compliance

GET  /api/compliance/                 List all devices with baseline + last-check status
GET  /api/compliance/<device_id>      Full drift history for one device
POST /api/compliance/<device_id>/capture   Capture current running-config as golden baseline
POST /api/compliance/<device_id>/check     Run an on-demand drift check right now
DELETE /api/compliance/<device_id>/baseline  Delete baseline (opt this device out)
GET  /api/compliance/<device_id>/baseline   Download raw baseline text
"""

from flask import Blueprint, jsonify, request, current_app
import store
from services import drift as drift_svc

bp = Blueprint("compliance", __name__, url_prefix="/api/compliance")


def _safe_device(device_id: str):
    d = store.get_device(device_id)
    if not d:
        return None, jsonify({"error": "Device not found"}), 404
    return d, None, None


def _ssh_error_message(device: dict, e: Exception) -> str:
    """Turn a raw Netmiko/Paramiko exception into something actionable."""
    raw = str(e).strip().splitlines()[0][:200] if str(e).strip() else type(e).__name__
    low = str(e).lower()
    dt  = device.get("device_type", "?")
    if "authentication" in low or "auth" in low and "fail" in low:
        hint = "Username/password rejected — check the credentials in Settings/devices.yaml."
    elif "timed out" in low or "timeout" in low or "unable to connect" in low:
        hint = f"Cannot reach {device.get('ip')}:{device.get('ssh_port', 22)} — check IP, port and SSH being enabled."
    elif "socket is closed" in low or "eof" in low or "pattern not detected" in low:
        hint = (f"Device closed the session. device_type is '{dt}' — make sure it matches the real OS "
                "(cisco_xr, cisco_ios, cisco_nxos, arista_eos, juniper, nokia_srl).")
    else:
        hint = f"device_type is '{dt}'."
    return f"SSH failed on {device.get('name')}: {raw}. {hint}"


# ── List ──────────────────────────────────────────────────────────────────────

@bp.get("/")
def list_compliance():
    """Return all devices annotated with their baseline + last drift status."""
    result = []
    for device in store.get_all_devices():
        dev_id   = device["id"]
        baseline = drift_svc.get_baseline(dev_id)
        history  = drift_svc.get_drift_history(dev_id)
        meta     = store.get_baseline_meta(dev_id)

        last_check  = history[0] if history else None
        last_status = last_check["status"] if last_check else "never"

        result.append({
            "id":           dev_id,
            "name":         device["name"],
            "ip":           device["ip"],
            "vendor":       device["vendor"],
            "os_type":      device["os_type"],
            "has_ssh":      bool(device.get("ssh_user")),
            "has_baseline": baseline is not None,
            "baseline_meta": meta,
            "last_checked": last_check["checked_at"] if last_check else None,
            "last_status":  last_status,
            "last_changed": last_check["changed"] if last_check else 0,
        })

    return jsonify(result)


# ── Device history ────────────────────────────────────────────────────────────

@bp.get("/<device_id>")
def device_compliance(device_id):
    d, err, code = _safe_device(device_id)
    if err:
        return err, code

    baseline = drift_svc.get_baseline(device_id)
    history  = drift_svc.get_drift_history(device_id)
    meta     = store.get_baseline_meta(device_id)

    return jsonify({
        "device_id":    device_id,
        "device_name":  d["name"],
        "has_baseline": baseline is not None,
        "baseline_meta": meta,
        "baseline_lines": len(baseline) if baseline else 0,
        "history":      history,
    })


# ── Baseline download ─────────────────────────────────────────────────────────

@bp.get("/<device_id>/baseline")
def get_baseline(device_id):
    d, err, code = _safe_device(device_id)
    if err:
        return err, code

    baseline = drift_svc.get_baseline(device_id)
    if baseline is None:
        return jsonify({"error": "No baseline captured for this device"}), 404

    return jsonify({
        "device_id":   device_id,
        "device_name": d["name"],
        "lines":       baseline,
        "text":        "\n".join(baseline),
    })


# ── Capture baseline ──────────────────────────────────────────────────────────

@bp.post("/<device_id>/capture")
def capture_baseline(device_id):
    """SSH into device, grab running-config, store as golden baseline."""
    d, err, code = _safe_device(device_id)
    if err:
        return err, code

    if not d.get("ssh_user"):
        return jsonify({"error": "No SSH credentials configured for this device"}), 400

    try:
        raw = drift_svc.fetch_running_config(d)
    except Exception as e:
        return jsonify({"error": _ssh_error_message(d, e)}), 502

    if not raw or len(raw.strip()) < 20:
        return jsonify({"error": "Running-config output was empty — check SSH permissions"}), 502

    result = drift_svc.set_baseline(device_id, raw)

    current_app.config["broadcast"]("compliance:baseline_captured", {
        "device_id":   device_id,
        "device_name": d["name"],
        **result,
    })

    return jsonify({
        "success":      True,
        "device_name":  d["name"],
        "line_count":   result["line_count"],
        "captured_at":  result["captured_at"],
    })


# ── On-demand check ───────────────────────────────────────────────────────────

@bp.post("/<device_id>/check")
def check_now(device_id):
    """Run an immediate drift check for one device."""
    d, err, code = _safe_device(device_id)
    if err:
        return err, code

    baseline = drift_svc.get_baseline(device_id)
    if baseline is None:
        return jsonify({"error": "No baseline captured — capture one first"}), 400

    if not d.get("ssh_user"):
        return jsonify({"error": "No SSH credentials configured"}), 400

    record = drift_svc.check_device(d)
    if record is None:
        return jsonify({"error": "Check failed — see server logs"}), 502

    return jsonify(record)


# ── Delete baseline ───────────────────────────────────────────────────────────

@bp.delete("/<device_id>/baseline")
def delete_baseline(device_id):
    d, err, code = _safe_device(device_id)
    if err:
        return err, code

    drift_svc.delete_baseline(device_id)
    return jsonify({"success": True, "device_name": d["name"]})
