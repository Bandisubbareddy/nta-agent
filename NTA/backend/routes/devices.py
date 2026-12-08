"""
Devices routes — /api/devices (store.py backed, replaces the old
SQLAlchemy version so device IDs match what the rest of the v2 pipeline
— alerts, tickets, incidents — already uses).
"""
from flask import Blueprint, jsonify, request
import store
from services.ssh import test_connection
from services.snmp import test_snmp, get_interface_states
from services.ssh import run_command as ssh_run_command
import hardening

bp = Blueprint("devices", __name__, url_prefix="/api/devices")


def _latest(series):
    return series[-1]["value"] if series else None


@bp.get("/metrics")
def fleet_metrics():
    """Latest CPU / memory / latency for every device — feeds the Overview charts."""
    out = []
    for d in store.get_all_devices():
        h = store.get_device_metric_history(d["id"])
        out.append({
            "id": d["id"], "name": d["name"], "status": d.get("status"),
            "cpu": _latest(h["cpu_pct"]), "mem": _latest(h["mem_pct"]),
            "latency": _latest(h["avg_latency_ms"]), "loss": _latest(h["loss_pct"]),
        })
    return jsonify(out)


@bp.get("/<device_id>/overview")
def device_overview(device_id):
    """Everything the device page needs in one call: identity, live CPU/memory
    (+ history for the graphs), hardware/software facts, interfaces and the
    device's open issues. `?refresh=1` re-collects over SSH instead of
    serving what the health loop and hardware cache already have."""
    from services import health, pipeline, hardware
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "device not found"}), 404

    refresh = request.args.get("refresh") == "1"
    errors = []
    can_ssh = bool(device.get("ssh_user")) and device.get("status") != "down"

    hist = store.get_device_metric_history(device_id)
    if can_ssh and (refresh or not hist["cpu_pct"]):
        try:
            v = health._parse_cpu_pct(ssh_run_command(device, health._cpu_command(device)), device)
            if v is not None:
                pipeline.write_metric(device, "cpu_pct", v)
        except Exception as e:
            errors.append(f"CPU: {e}")
        try:
            v = health._parse_memory_pct(ssh_run_command(device, health._memory_command(device)), device)
            if v is not None:
                pipeline.write_metric(device, "mem_pct", v)
        except Exception as e:
            errors.append(f"Memory: {e}")
        hist = store.get_device_metric_history(device_id)

    hw = None
    if can_ssh:
        try:
            hw = hardware.get_hardware(device, force=refresh)
        except Exception as e:
            errors.append(f"Hardware: {e}")
    else:
        hw = hardware.peek(device_id)

    ifaces = [{"name": n, "status": s} for n, s in sorted(store.get_interface_states(device_id).items())]
    from services import access
    alerts = access.filter_alerts([a for a in store.get_all_alerts() if a.get("device_id") == device_id])

    return jsonify({
        "device": store.safe_device(device),
        "metrics": {
            "cpu": _latest(hist["cpu_pct"]), "mem": _latest(hist["mem_pct"]),
            "latency": _latest(hist["avg_latency_ms"]), "loss": _latest(hist["loss_pct"]),
            "history": hist,
        },
        "hardware": hw,
        "interfaces": ifaces,
        "alerts": alerts,
        "errors": errors,
    })


@bp.get("")
def list_devices():
    return jsonify([store.safe_device(d) for d in store.get_all_devices()])


@bp.get("/<device_id>")
def get_device(device_id):
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "device not found"}), 404
    return jsonify(store.safe_device(device))


@bp.post("")
def add_device():
    data = request.get_json(force=True)
    if not data.get("name") or not data.get("ip"):
        return jsonify({"error": "name and ip are required"}), 400
    name, ip = data["name"].strip(), data["ip"].strip()
    if store.get_device_by_name(name):
        return jsonify({"error": f"a device named '{name}' already exists"}), 400
    if store.get_device_by_ip(ip):
        return jsonify({"error": f"a device with IP {ip} already exists"}), 400
    data["name"], data["ip"] = name, ip
    device = store.add_device(data)
    return jsonify(store.safe_device(device)), 201


@bp.put("/<device_id>")
@bp.patch("/<device_id>")
def update_device(device_id):
    """Edit a device (name, IP, type, role, SSH/SNMP settings). An empty or
    missing ssh_pass keeps the stored password. Changing the address or
    credentials drops the cached SSH session and re-polls the device."""
    data = request.get_json(force=True) or {}
    device, err = store.update_device(device_id, data)
    if err == "device not found":
        return jsonify({"error": err}), 404
    if err:
        return jsonify({"error": err}), 400
    try:
        from services.poller import poll_device as _poll_device
        import threading
        threading.Thread(target=_poll_device, args=(device,), daemon=True).start()
    except Exception:
        pass
    return jsonify(store.safe_device(device))


@bp.delete("/<device_id>")
def delete_device(device_id):
    ok = store.delete_device(device_id)
    if not ok:
        return jsonify({"error": "device not found"}), 404
    return "", 204


@bp.post("/<device_id>/test")
def test_device(device_id):
    """Reachability check used by the 'Test' button — pings + SSHes + SNMPs
    the device without waiting for the next poll cycle."""
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "device not found"}), 404
    ssh_result = test_connection(device)
    snmp_result = test_snmp(device)
    reachable = ssh_result.get("reachable") or snmp_result.get("reachable")
    store.update_device_status(device_id, "up" if reachable else "down")
    return jsonify({"ssh": ssh_result, "snmp": snmp_result, "reachable": reachable})


@bp.post("/<device_id>/poll")
def poll_device(device_id):
    """Force an immediate poll of this one device outside the normal
    interval — same code path services/poller.py uses on its schedule."""
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "device not found"}), 404
    from services.poller import poll_device as _poll_device
    _poll_device(device)
    return jsonify(store.safe_device(store.get_device(device_id)))


@bp.post("/<device_id>/command")
def run_command(device_id):
    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "device not found"}), 404
    data = request.get_json(force=True)
    command = data.get("command", "")
    # The dashboard CLI box is read-only: show/display/ping/traceroute, one line, no redirects.
    problem = hardening.validate_readonly_command(command)
    if problem:
        return jsonify({"error": problem}), 400
    try:
        output = ssh_run_command(device, command)
    except Exception as e:
        return jsonify({"error": f"could not run the command: {e}"}), 502
    return jsonify({"output": output})
