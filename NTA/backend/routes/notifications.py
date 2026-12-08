"""
Notifications routes — /api/notifications

GET  /api/notifications/status        Which channels are configured + severity filter
POST /api/notifications/test          Send a test notification on all channels
GET  /api/notifications/log           Last N notification attempts (in-memory)
"""

import os
import time
from datetime import datetime, timezone
from flask import Blueprint, jsonify, request
from services import notifier, sms, access
import store

bp = Blueprint("notifications", __name__, url_prefix="/api/notifications")

# ── In-memory notification log ─────────────────────────────────────────────────
# Each entry: {event, ticket_id, severity, channels, ts, status}
_log: list[dict] = []
MAX_LOG = 200

_original_notify = notifier.notify

def _logging_notify(event: str, ticket: dict):
    """Wrap notifier.notify to record every attempt in _log."""
    entry = {
        "event":     event,
        "ticket_id": ticket.get("id", "—"),
        "severity":  ticket.get("severity", "—"),
        "device":    ticket.get("device_name", "—"),
        "channels":  notifier.configured_channels(),
        "ts":        datetime.now(timezone.utc).isoformat(),
    }
    _log.insert(0, entry)
    if len(_log) > MAX_LOG:
        _log.pop()
    _original_notify(event, ticket)

# Monkey-patch so all callers automatically get logging
notifier.notify = _logging_notify


# ── Routes ─────────────────────────────────────────────────────────────────────

@bp.get("/status")
def status():
    return jsonify({
        "channels":          notifier.configured_channels(),
        "notify_severities": [x.strip() for x in os.getenv("NOTIFY_SEVERITIES", "P1,P2").split(",") if x.strip()],
        "any_configured":    len(notifier.configured_channels()) > 0,
        "sms":               sms.configured(),       # SMS goes to people who have a mobile number saved
    })


@bp.post("/test")
def send_test():
    """Fire a test notification on every configured channel."""
    fake_ticket = {
        "id":            "TKT-TEST",
        "device_name":   request.json.get("device_name", "test-router-01") if request.json else "test-router-01",
        "severity":      "P1",
        "status":        "open",
        "title":         "test-router-01 — Link Down (TEST)",
        "description":   "TEST: Interface GigabitEthernet0/0 is DOWN on test-router-01 (10.0.0.1).",
        "auto_remediated": False,
        "rca_summary":   "This is a test notification from NetFault Monitor. If you received it, your integration is working correctly.",
        "fix_applied":   "interface GigabitEthernet0/0\n no shutdown",
        "ai_confidence": 95,
        "created_at":    datetime.now(timezone.utc).isoformat(),
        "resolved_at":   None,
    }

    channels = notifier.configured_channels()
    if not channels:
        return jsonify({
            "success": False,
            "error":   "No notification channels configured. Add SLACK_WEBHOOK_URL, TEAMS_WEBHOOK_URL, NOTIFY_WEBHOOK_URL, or SMTP_* to your .env file.",
            "channels": [],
        }), 400

    # Fires BOTH stages of the workflow so you can preview each message:
    #   "created"   -> what happened + when (no root cause)
    #   "diagnosed" -> root cause + commands (what Diagnose sends)
    # Optional body {"event": "created" | "diagnosed"} to send just one.
    only = (request.json or {}).get("event")
    events = [only] if only in ("created", "diagnosed") else ["created", "diagnosed"]
    for ev in events:
        notifier.notify(ev, fake_ticket)
    return jsonify({
        "success":  True,
        "channels": channels,
        "events":   events,
        "message":  f"Test notification ({', '.join(events)}) fired on: {', '.join(channels)}",
    })


@bp.get("/log")
def get_log():
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), MAX_LOG))
    except ValueError:
        limit = 50
    rows = list(_log)
    if access.is_restricted():            # a team only sees notifications about its own tickets
        rows = [r for r in rows if access.can_see_ticket(store.get_ticket(r.get("ticket_id") or ""))]
    return jsonify(rows[:limit])