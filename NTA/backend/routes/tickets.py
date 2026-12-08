"""
Tickets routes — /api/tickets (store.py backed). This is the "Create Ticket
in Database" box of the pipeline diagram, surfaced to the dashboard:
services/correlation.py writes tickets here the moment a new incident
opens; this module just reads/updates them.
"""
from flask import Blueprint, jsonify, request
import store
from services import notifier, correlation, access

bp = Blueprint("tickets", __name__, url_prefix="/api/tickets")


@bp.get("")
def list_tickets():
    status_filter = request.args.get("status")
    correlation.ensure_tickets()          # no active alarm without an open ticket
    tickets = access.filter_tickets(store.get_all_tickets())     # a team only ever sees its own tickets
    if status_filter:
        tickets = [t for t in tickets if t["status"] == status_filter]
    elif request.args.get("include_resolved") not in ("1", "true"):
        tickets = [t for t in tickets if t["status"] != "resolved"]      # resolved tickets are not shown
    return jsonify([store.enrich_ticket(t) for t in tickets])


@bp.post("/dedupe")
def dedupe_tickets():
    """Merge open tickets that describe the same issue (Tickets tab button)."""
    removed = store.merge_duplicate_tickets()
    return jsonify({"merged": removed, "tickets": store.get_all_tickets()})


@bp.post("/assign-unassigned")
def assign_unassigned():
    """Give every open ticket that has nobody an assignee (Tickets tab button). No email is sent."""
    from services import ownership
    n = ownership.assign_unassigned()
    return jsonify({"assigned": n, "tickets": store.get_all_tickets()})


@bp.get("/summary")
def summary():
    """Aggregate used by the dashboard's summary cards."""
    tickets = access.filter_tickets(store.get_all_tickets())
    return jsonify({
        "open":          sum(1 for t in tickets if t["status"] == "open"),
        "investigating": sum(1 for t in tickets if t["status"] == "investigating"),
        "resolved":      sum(1 for t in tickets if t["status"] == "resolved"),
        "total":         len(tickets),
    })


def _visible_ticket(ticket_id):
    """The ticket, or None if it does not exist OR belongs to another team (same 404 either way,
    so nobody can probe which ticket ids exist)."""
    t = store.get_ticket(ticket_id)
    return t if t and access.can_see_ticket(t) else None


def _ticket_for_alert(alert_id):
    """The ticket behind an Issues-page row (shared logic lives in store)."""
    return store.ticket_for_alert(store.get_alert(alert_id) or {"id": alert_id})


@bp.get("/for-alert/<alert_id>")
def ticket_for_alert(alert_id):
    ticket = _ticket_for_alert(alert_id)
    if not ticket or not access.can_see_ticket(ticket):
        return jsonify({"error": "No ticket found for this issue"}), 404
    return jsonify(store.enrich_ticket(ticket))


@bp.get("/<ticket_id>/metrics")
def ticket_metrics(ticket_id):
    """Before/after sparkline data for one ticket (MetricsChart.jsx)."""
    if not _visible_ticket(ticket_id):
        return jsonify({"error": "Ticket not found"}), 404
    return jsonify(store.get_ticket_metrics(ticket_id) or {"before": [], "after": []})


@bp.get("/<ticket_id>")
def get_ticket(ticket_id):
    ticket = _visible_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    return jsonify(store.enrich_ticket(ticket))


EDITABLE = {"title", "description", "severity", "status", "assigned_to", "notes"}
SEVERITIES = ("P1", "P2", "P3", "P4")
STATUSES = ("open", "investigating", "in-progress", "resolved")
_LIMITS = {"title": 255, "description": 4000, "assigned_to": 120, "notes": 4000}


@bp.patch("/<ticket_id>")
def update_ticket(ticket_id):
    """Edit a ticket from the dashboard's Edit dialog. Only whitelisted
    fields are accepted and every value is validated; status changes go
    through resolve/reopen so the alert + incident behind the ticket stay in
    step (a bare status write would leave the Issues page out of sync)."""
    ticket = _visible_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    data = request.get_json(force=True, silent=True) or {}

    unknown = set(data) - EDITABLE
    if unknown:
        return jsonify({"error": f"Field(s) not editable: {', '.join(sorted(unknown))}"}), 400

    changes = {}
    for key, raw in data.items():
        val = "" if raw is None else str(raw).strip()
        if key == "title":
            val = " ".join(val.split())
            if not val:
                return jsonify({"error": "Title cannot be empty"}), 400
        if key == "severity" and val not in SEVERITIES:
            return jsonify({"error": f"Severity must be one of: {', '.join(SEVERITIES)}"}), 400
        if key == "status" and val not in STATUSES:
            return jsonify({"error": f"Status must be one of: {', '.join(STATUSES)}"}), 400
        if key in _LIMITS and len(val) > _LIMITS[key]:
            return jsonify({"error": f"{key.replace('_', ' ').title()} must be {_LIMITS[key]} characters or fewer"}), 400
        changes[key] = val

    new_status = changes.pop("status", None)
    if changes:
        store.update_ticket(ticket_id, changes)

    if new_status and new_status != ticket["status"]:
        if new_status == "resolved":
            store.resolve_ticket(ticket_id)
            try:
                notifier.notify("ticket_resolved", store.get_ticket(ticket_id))
            except Exception as e:
                print(f"[TICKETS] Resolve notification failed for {ticket_id}: {e}")
        elif ticket["status"] == "resolved":
            store.reopen_ticket(ticket_id, count_occurrence=False)
            if new_status != "open":
                store.update_ticket(ticket_id, {"status": new_status})
        else:
            store.update_ticket(ticket_id, {"status": new_status})
            if new_status in ("in-progress", "investigating"):
                try:
                    from services import ownership
                    ownership.acknowledge(ticket_id, by="dashboard")
                except Exception as e:
                    print(f"[TICKETS] Ack bookkeeping failed for {ticket_id}: {e}")
    return jsonify(store.get_ticket(ticket_id))


@bp.patch("/<ticket_id>/resolve")
def resolve_ticket(ticket_id):
    ticket = _visible_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    store.resolve_ticket(ticket_id)
    resolved = store.get_ticket(ticket_id)
    try:
        notifier.notify("ticket_resolved", resolved)
    except Exception as e:
        print(f"[TICKETS] Resolve notification failed for {ticket_id}: {e}")
    return jsonify(resolved)


@bp.post("/<ticket_id>/diagnose")
def diagnose_ticket(ticket_id):
    """Kept for parity with the old API shape; the richer, streaming
    version of this lives at POST /api/diagnostics/run-stream/<alert_id>,
    which the React dashboard's 'Diagnose' button actually calls."""
    ticket = _visible_ticket(ticket_id)
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    return jsonify({
        "message": "Use POST /api/diagnostics/run-stream/<alert_id> for live diagnosis.",
        "alert_id": ticket.get("alert_id"),
    }), 200
