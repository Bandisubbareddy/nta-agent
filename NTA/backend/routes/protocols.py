"""
Protocol monitoring API — /api/protocols

  GET    /api/protocols/<device_id>                      what the app remembers + expectations
  PUT    /api/protocols/<device_id>/expected             set expected neighbors / required routes
  POST   /api/protocols/<device_id>/expected/learn       "everything seen working is expected"
  POST   /api/protocols/<device_id>/routes/accept        current route count = new normal
  DELETE /api/protocols/<device_id>/neighbors/<proto>/<key>   neighbor removed on purpose
"""
import re
from flask import Blueprint, jsonify, request
import store
from services import protocols

bp = Blueprint("protocols", __name__, url_prefix="/api/protocols")

_PROTOS = ("bgp", "ospf", "isis", "ldp", "bfd")
_KEY_RE = re.compile(r"^[\w.:\-/]{1,64}$")


def _device_or_404(device_id):
    d = store.get_device(device_id)
    return d, (None if d else (jsonify({"error": "device not found"}), 404))


@bp.get("/<device_id>")
def get_state(device_id):
    d, err = _device_or_404(device_id)
    if err:
        return err
    snap = protocols.snapshot(device_id)
    return jsonify({
        "device": d["name"],
        "expected_neighbors": d.get("expected_neighbors") or {},
        "expected_routes": d.get("expected_routes") or [],
        "neighbors": {p: {k: {"up": r.get("up"), "ever_up": r.get("ever_up"), "iface": r.get("iface", ""),
                              "last_seen": r.get("last_seen")} for k, r in recs.items()}
                      for p, recs in snap["neighbors"].items()},
        "route_baseline": snap["routes"].get("baseline"),
        "route_last": snap["routes"].get("last"),
        "flap_held_until": snap["flap_until"],
    })


@bp.put("/<device_id>/expected")
def set_expected(device_id):
    d, err = _device_or_404(device_id)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    if "neighbors" in body:
        nb = body["neighbors"]
        if not isinstance(nb, dict):
            return jsonify({"error": "neighbors must be an object like {\"ospf\": [\"10.0.0.2\"]}"}), 400
        clean = {}
        for proto, items in nb.items():
            if proto not in _PROTOS:
                return jsonify({"error": f"unknown protocol '{proto}' (use {', '.join(_PROTOS)})"}), 400
            if not isinstance(items, list) or len(items) > 200 or \
                    any(not isinstance(i, str) or not _KEY_RE.match(i.strip()) for i in items):
                return jsonify({"error": f"{proto}: give a list of neighbor ids (letters, digits . : - /)"}), 400
            if items:
                clean[proto] = sorted({i.strip() for i in items})
        d["expected_neighbors"] = clean
    if "routes" in body:
        rt = body["routes"]
        if not isinstance(rt, list) or len(rt) > protocols.MAX_EXPECTED_ROUTES or \
                any(not isinstance(r, str) or not protocols._PREFIX_RE.match(r.strip()) for r in rt):
            return jsonify({"error": f"routes must be a list of up to {protocols.MAX_EXPECTED_ROUTES} prefixes like 10.1.0.0/16"}), 400
        d["expected_routes"] = [r.strip() for r in rt]
    store.save_device_to_yaml(d)
    return jsonify({"expected_neighbors": d.get("expected_neighbors") or {},
                    "expected_routes": d.get("expected_routes") or []})


@bp.post("/<device_id>/expected/learn")
def learn_expected(device_id):
    d, err = _device_or_404(device_id)
    if err:
        return err
    learned = {p: sorted(protocols.seen_keys(device_id, p)) for p in _PROTOS}
    d["expected_neighbors"] = {p: v for p, v in learned.items() if v}
    store.save_device_to_yaml(d)
    return jsonify({"expected_neighbors": d["expected_neighbors"]})


@bp.post("/<device_id>/routes/accept")
def accept_routes(device_id):
    d, err = _device_or_404(device_id)
    if err:
        return err
    base = protocols.accept_route_baseline(device_id)
    if not base:
        return jsonify({"error": "no route measurement yet — wait one routing cycle"}), 409
    return jsonify({"baseline": base})


@bp.delete("/<device_id>/neighbors/<proto>/<path:key>")
def forget(device_id, proto, key):
    d, err = _device_or_404(device_id)
    if err:
        return err
    if not protocols.forget_neighbor(device_id, proto, key):
        return jsonify({"error": "neighbor not in memory"}), 404
    return jsonify({"forgotten": key})
