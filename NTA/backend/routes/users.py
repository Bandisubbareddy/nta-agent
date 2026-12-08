"""
Users routes — /api/users

The people a ticket can be emailed to (Settings page -> Users). Stored in
the `users` table of nta.db and kept permanently.

GET    /api/users            list users
GET    /api/users/roles      roles the Add-user form offers
POST   /api/users            {"username", "email", "role", "phone"?}   phone is optional: with one, alerts also arrive as SMS
PATCH  /api/users/<id>       {"username"?, "email"?, "role"?, "phone"?}  edit any of them; phone "" clears the mobile number
POST   /api/users/<id>/test-sms                                         send that person a test SMS
GET    /api/users/sms        is an SMS provider configured?
DELETE /api/users/<id>
"""
import re
from datetime import datetime
from flask import Blueprint, jsonify, request
from db import db
import models
from services import sms

bp = Blueprint("users", __name__, url_prefix="/api/users")

# A person's role decides which team they join: every user whose role is
# "Hardware" is in the Hardware team and takes turns on hardware tickets, etc.
# (same names as the issue domains in services/ownership.py). Manager / Admin
# are for owners and escalation contacts and belong to no team.
TEAM_ROLES = ["Hardware", "Optical", "Interface", "Routing", "Security", "Config", "Performance", "Connectivity"]
ROLES = TEAM_ROLES + ["Manager", "Admin"]
_LEGACY_ROLES = ["Network Engineer", "NOC Operator", "Viewer"]     # old users keep working; not offered any more
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


@bp.get("")
def list_users():
    rows = models.User.query.order_by(models.User.username.asc()).all()
    return jsonify([u.to_dict() for u in rows])


@bp.get("/roles")
def list_roles():
    return jsonify(ROLES)


@bp.get("/sms")
def sms_status():
    return jsonify({"configured": sms.configured(), "provider": sms.provider() or None})


@bp.post("")
def add_user():
    data = request.get_json(force=True) or {}
    username = " ".join(str(data.get("username") or "").split())
    email = str(data.get("email") or "").strip().lower()
    role = str(data.get("role") or "").strip()

    if not username:
        return jsonify({"error": "Username is required"}), 400
    if len(username) > 64:
        return jsonify({"error": "Username must be 64 characters or fewer"}), 400
    if not _EMAIL_RE.match(email) or len(email) > 255:
        return jsonify({"error": "Enter a valid email address"}), 400
    if role not in ROLES + _LEGACY_ROLES:
        return jsonify({"error": f"Role must be one of: {', '.join(ROLES)}"}), 400
    if models.User.query.filter_by(email=email).first():
        return jsonify({"error": f"{email} is already added"}), 409
    try:
        phone = sms.normalize_phone(data.get("phone"))      # optional: "" when not given
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    user = models.User(username=username, email=email, phone=phone or None, role=role,
                       created_at=datetime.utcnow().isoformat())
    db.session.add(user)
    db.session.commit()
    return jsonify(user.to_dict()), 201


@bp.patch("/<int:user_id>")
def update_user(user_id):
    user = models.User.query.get(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(force=True) or {}
    old_name = user.username

    if "username" in data:
        username = " ".join(str(data.get("username") or "").split())
        if not username:
            return jsonify({"error": "Username is required"}), 400
        if len(username) > 64:
            return jsonify({"error": "Username must be 64 characters or fewer"}), 400
        user.username = username
    if "email" in data:
        email = str(data.get("email") or "").strip().lower()
        if not _EMAIL_RE.match(email) or len(email) > 255:
            return jsonify({"error": "Enter a valid email address"}), 400
        clash = models.User.query.filter(models.User.email == email, models.User.id != user.id).first()
        if clash:
            return jsonify({"error": f"{email} is already used by {clash.username}"}), 409
        user.email = email
    if "role" in data:
        role = str(data.get("role") or "").strip()
        # a user may keep an old role they already have, but can't be moved onto one that isn't offered
        if role not in ROLES and role != user.role:
            return jsonify({"error": f"Role must be one of: {', '.join(ROLES)}"}), 400
        user.role = role
    if "phone" in data:
        try:
            user.phone = sms.normalize_phone(data.get("phone")) or None
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    db.session.commit()

    # Tickets remember who they are assigned to by name -- keep them pointing at the same person.
    if user.username != old_name:
        try:
            import store
            for t in store.get_all_tickets():
                if (t.get("assigned_to") or "").strip() == old_name:
                    store.update_ticket(t["id"], {"assigned_to": user.username})
        except Exception as e:
            print(f"[USERS] could not rename assignee on tickets: {e}")
    return jsonify(user.to_dict())


@bp.post("/<int:user_id>/test-sms")
def test_sms(user_id):
    user = models.User.query.get(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    if not user.phone:
        return jsonify({"error": f"{user.username} has no mobile number saved"}), 400
    if not sms.configured():
        return jsonify({"error": "SMS is not set up yet. Set SMS_PROVIDER (and its keys) in backend/.env and restart the backend."}), 400
    fields = {"severity": "P2", "device": "TEST-DEVICE", "title": "Test SMS", "id": "TEST", "domain": "Test",
              "headline": "This is a test alert from NetFault Monitor.", "link": "", "event": "test"}
    sent, failed = sms.send_sms([user.phone], sms.build_text(fields), fields)      # same wording rules as real alerts
    if failed:
        return jsonify({"error": failed[0][1]}), 502
    return jsonify({"success": True, "to": user.phone})


@bp.delete("/<int:user_id>")
def delete_user(user_id):
    user = models.User.query.get(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    db.session.delete(user)
    db.session.commit()
    return jsonify({"success": True, "id": user_id})
