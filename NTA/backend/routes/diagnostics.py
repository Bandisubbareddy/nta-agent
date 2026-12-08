import json
import random
import textwrap
from datetime import datetime
from flask import Blueprint, jsonify, request, Response, current_app, stream_with_context
import store
from services.diagnostics import run_diagnostic, continue_chat
from services.ssh import apply_remediation
import hardening
from services import notifier, access

bp = Blueprint("diagnostics", __name__, url_prefix="/api/diagnostics")


def _session_visible(session_id: str) -> bool:
    """A diagnosis session belongs to the alarm it was started for; only that alarm's team may use it."""
    if not access.is_restricted():
        return True
    sess = store.get_diag_session(session_id)
    return bool(sess) and access.can_see_alert(store.get_alert(sess.get("alert_id") or ""))


def _auto_resolve_after_diagnosis(ticket, alert, broadcast):
    """Diagnosis finished -> close the ticket (and the alarm / incident behind it).
    Switch off with AUTO_RESOLVE_ON_DIAGNOSIS=false in backend/.env. Note: if the fault is still
    present the collector will raise it again on its next cycle, as a fresh ticket."""
    import os
    if os.getenv("AUTO_RESOLVE_ON_DIAGNOSIS", "true").strip().lower() in ("0", "false", "no", "off"):
        return ticket
    try:
        store.update_ticket(ticket["id"], {"notes": ((ticket.get("notes") or "") + "\nAuto-resolved: diagnosis completed.").strip()})
        store.resolve_ticket(ticket["id"])
        resolved = store.get_ticket(ticket["id"])
        try:
            notifier.notify("ticket_resolved", resolved)
        except Exception as e:
            print(f"[DIAG] resolve notification failed for {ticket['id']}: {e}")
        if broadcast:
            broadcast("alert:resolved", {"id": alert["id"]})
            broadcast("ticket:updated", {"id": ticket["id"], "device": ticket.get("device_name")})
        return resolved
    except Exception as e:
        print(f"[DIAG] auto-resolve failed for {ticket.get('id')}: {e}")
        return ticket



def _log_diagnosis(device: dict, alert: dict, result: dict, broadcast=None):
    """Print the core issue and the fix side by side in the console,
    so operators tailing the logs can see cause -> remediation at a glance.
    Also emits a 'log:entry' SSE event so the frontend Logs tab can render
    the same issue/solution pair.

    Not every issue has an automated CLI fix (e.g. a device that's fully
    unreachable can't be SSH'd into to run remediation commands at all).
    When result["fix_blocks"] is empty, we don't leave the Solution column
    blank — we fall back to manual troubleshooting steps so the operator
    still has something actionable, either issue-type-specific guidance
    (_MANUAL_STEPS below) or a generic "no automated fix" message.
    """
    rca = result.get("rca", "") or "(no root cause extracted)"
    issue_lines = textwrap.wrap(rca, 45) or ["(none)"]

    fix_blocks = result.get("fix_blocks", [])
    if fix_blocks:
        solution_lines = fix_blocks
    else:
        solution_lines = _manual_steps_for(alert.get("type", ""))

    fix_text  = "\n---\n".join(solution_lines) or "(no commands)"
    fix_lines = fix_text.splitlines() or ["(none)"]

    left_w  = 45
    right_w = 45
    rows    = max(len(issue_lines), len(fix_lines))

    header = f"{'CORE ISSUE':<{left_w}} | {'SOLUTION (commands)':<{right_w}}"
    sep    = f"{'-'*left_w}-+-{'-'*right_w}"
    body   = []
    for i in range(rows):
        l = issue_lines[i] if i < len(issue_lines) else ""
        r = fix_lines[i]   if i < len(fix_lines)   else ""
        body.append(f"{l:<{left_w}} | {r:<{right_w}}")

    print(
        f"\n[DIAGNOSIS COMPLETE] {device['name']}  ({alert.get('type','?')})  "
        f"confidence={result.get('confidence', '?')}%\n"
        + header + "\n" + sep + "\n" + "\n".join(body) + "\n"
    )

    if broadcast:
        broadcast("log:entry", {
            "kind":       "diagnosis_complete",
            "alertId":    alert.get("id"),          # lets the live stream show it only to the right team
            "device":     device["name"],
            "alertType":  alert.get("type", "?"),
            "confidence": result.get("confidence", "?"),
            "issue":      rca,
            "solution":   solution_lines,
            "timestamp":  datetime.utcnow().isoformat(),
        })


# Issue-type-specific manual guidance, used whenever the AI diagnosis
# doesn't produce a CLI fix block (most commonly because the device can't
# be SSH'd into — e.g. it's fully unreachable — so there's nothing to
# execute automatically). Keyed by the alert "type" field.
_MANUAL_STEPS = {
    "Device Unreachable": [
        "1. Verify physical power and cabling to the device.",
        "2. Check the upstream switch/router port the device is connected to.",
        "3. Confirm the device's management IP is still correctly configured "
        "(console access may be required if it's fully unreachable).",
        "4. Check for a recent change (config push, maintenance window, "
        "power event) that coincides with the outage.",
        "5. Escalate to on-site/hands-and-eyes if the device does not "
        "respond after the above checks.",
    ],
    "SSH Unreachable": [
        "1. Confirm the SSH/VTY service is enabled and not rate-limited.",
        "2. Check ACLs on the vty lines or management interface.",
        "3. Verify credentials configured in devices.yaml are current.",
        "4. Try console or SNMP access as a fallback to inspect device state.",
    ],
    "Environmental Alarm": [
        "1. Identify the specific sensor (temperature/fan/power) from the "
        "alarm text above.",
        "2. Check site environmental conditions (HVAC, airflow, power feed).",
        "3. Physically inspect the device for failed fans/PSUs if on-site.",
        "4. Consider a maintenance window to replace faulty hardware.",
    ],
    "SNMP Trap Received": [
        "1. Cross-reference the trap OID against the vendor's MIB to "
        "identify the exact condition.",
        "2. Check the device's local event log around the same timestamp.",
        "3. If this recurs, add explicit handling for this trap OID.",
    ],
    "IS-IS Adjacency Down": [
        "1. Check the interface and the far-end device first; an adjacency cannot form over a dead link.",
        "2. Compare IS-IS level, area, authentication, MTU and hello/hold timers on both ends.",
        "3. Read the adjacency-change log for the exact reason (hold time expired, neighbor forgot us, etc.).",
        "4. After fixing the cause, reset the adjacency (clear clns neighbors / clear isis adjacency).",
    ],
    "LDP Session Down": [
        "1. Verify the IGP route to the peer's LDP router-id (usually its loopback).",
        "2. Check UDP/TCP 646 is not blocked by an ACL and that discovery (hello) sees the peer.",
        "3. Compare transport address, password and label protocol on both ends.",
        "4. Reset the session once fixed: clear mpls ldp neighbor <peer>.",
    ],
    "BFD Session Down": [
        "1. BFD reports a path problem — check the underlying interface and the path first.",
        "2. Check CPU and control-plane drops on both ends.",
        "3. Compare BFD interval/multiplier on both ends; relax them if the path is slow.",
        "4. Confirm BFD is enabled on both ends for the protocol it protects.",
    ],
    "BGP Session Flap": [
        "1. Read the neighbor's last-reset reason and time.",
        "2. Check the link/optic for errors or flaps at the same moment.",
        "3. Check CPU, hold-timer settings and control-plane drops on both ends.",
    ],
    "OSPF Adjacency Flap": [
        "1. Check the interface for errors/flaps at the same moment.",
        "2. Read the adjacency-change log for the reason (dead timer, BFD, interface down).",
        "3. Compare MTU, hello/dead timers and authentication on both ends.",
    ],
    "OSPF Adjacency Missing": [
        "1. Confirm the far end runs OSPF on its side of the link.",
        "2. Compare area, network type, hello/dead timers, MTU and authentication on both ends.",
        "3. Make sure the interface is not set passive and no ACL blocks protocol 89.",
    ],
    "Expected Neighbor Missing": [
        "1. Confirm the neighbor id in the expected list is correct for this device.",
        "2. Check that the interface is up and the peer is reachable.",
        "3. Compare the protocol parameters (AS/area/level, timers, auth) on both ends.",
        "4. If the neighbor was removed on purpose, delete it from the expected list.",
    ],
    "Route Table Change": [
        "1. Look for open BGP/OSPF/IS-IS/link alerts on this device and its neighbors; one of them usually explains it.",
        "2. Check which protocol's route count moved (show route summary).",
        "3. If the new count is intended, accept it as the baseline: POST /api/protocols/<device>/routes/accept.",
    ],
    "Route Missing": [
        "1. Find the protocol that should deliver the prefix and check that session/adjacency.",
        "2. Check the next hop is reachable and no policy filters the prefix.",
        "3. If the route is no longer required, remove it from the device's required-routes list.",
    ],
    "Monitoring Check Failed": [
        "1. Log in to the device manually with the saved credentials.",
        "2. Check VTY lines, max SSH sessions and any ACL that limits this server.",
        "3. Check the user's privilege level / AAA authorization for show commands.",
        "4. Run Diagnose again — it reconnects and proves a command works.",
    ],
    "Interface Errors": [
        "1. Confirm the flagged interface is a physical link, not a "
        "loopback/tunnel/SVI — virtual interfaces have no real CRC/error "
        "counters and this is likely a false positive.",
        "2. If physical, check cabling/SFP/transceiver seating and swap "
        "the patch cable if errors persist.",
        "3. Compare error counters against baseline — a one-time spike "
        "during a known event (e.g. a link flap) may not need action.",
        "4. If errors keep climbing, consider bouncing the interface "
        "during a maintenance window.",
    ],
}

_DEFAULT_MANUAL_STEPS = [
    "1. No automated CLI fix is available for this issue type.",
    "2. Review the root-cause summary above and the device's logs.",
    "3. Apply the appropriate manual remediation and resolve the ticket "
    "once confirmed.",
]


def _manual_steps_for(alert_type: str) -> list:
    steps = _MANUAL_STEPS.get(alert_type, _DEFAULT_MANUAL_STEPS)
    # Returned as a single block (one string with internal newlines) rather
    # than one list element per step, so the UI renders it as a continuous
    # numbered list instead of inserting a "---" divider between each line
    # (dividers are meant to separate distinct CLI command blocks).
    return ["\n".join(steps)]


@bp.post("/run/<alert_id>")
def run_diagnostic_sse(alert_id):
    """Start a diagnostic session. Streams results as Server-Sent Events."""
    alert = store.get_alert(alert_id)
    if not alert or not access.can_see_alert(alert):
        return jsonify({"error": "Alert not found"}), 404

    device = store.get_device(alert.get("device_id", "")) or store.get_device_by_name(alert["device_name"])
    if not device:
        return jsonify({"error": f"Device {alert['device_name']} not found"}), 404

    # Capture broadcast here — current_app proxy is only valid in request context,
    # not inside generator/threads
    broadcast = current_app.config["broadcast"]

    def generate():
        events = []

        def on_stream(data):
            events.append(data)

        try:
            result = run_diagnostic(device, alert, on_stream)
            _log_diagnosis(device, alert, result, broadcast)

            # A ticket for this alert already exists (auto-created the
            # instant the alert fired) — update it with the diagnosis
            # instead of creating a second ticket.
            ticket = store.get_open_ticket_for_alert(alert["id"])

            # Otherwise, check the Incident Engine: if this alert was
            # correlated into an incident that already has a ticket (e.g.
            # a second, related alert came in for the same root cause),
            # attach this diagnosis to that ticket instead of opening a
            # duplicate one for what NetFault Monitor should see as a single incident.
            incident_id = alert.get("incident_id")
            if not ticket and incident_id:
                incident = store.get_incident(incident_id)
                if incident and incident.get("ticket_id"):
                    ticket = store.get_ticket(incident["ticket_id"])

            if ticket:
                store.update_ticket(ticket["id"], {
                    "status":        "in-progress",
                    "rca_summary":   result["rca"],
                    "fix_applied":   "\n---\n".join(result["fix_blocks"]),
                    "ai_confidence": result["confidence"],
                    "raw_diag":      result["full_response"],
                    "auto_remediated": bool(result.get("remediated")),
                })
                ticket = store.get_ticket(ticket["id"])
            else:
                # Fallback for edge cases (e.g. ticket was somehow never
                # created) — create one now so diagnosis isn't lost.
                ticket = store.add_ticket({
                    "alert_id": alert["id"],
                    "title": f"{device['name']} — {alert['type']}",
                    "device_name": device["name"],
                    "device_id": device["id"],
                    "severity": alert["severity"],
                    "status": "in-progress",
                    "description": alert.get("description", ""),
                    "rca_summary": result["rca"],
                    "fix_applied": "\n---\n".join(result["fix_blocks"]),
                    "ai_confidence": result["confidence"],
                    "raw_diag": result["full_response"],
                })
                if incident_id:
                    store.set_incident_ticket(incident_id, ticket["id"])
                store.update_ticket(ticket["id"], {"auto_remediated": bool(result.get("remediated"))})
                ticket = store.get_ticket(ticket["id"])

            broadcast("ticket:updated", {"id": ticket["id"], "device": device["name"]})
            notifier.notify("diagnosed", ticket)
            ticket = _auto_resolve_after_diagnosis(ticket, alert, broadcast)

            # NOTE: deliberately NOT auto-resolving the alert just because
            # a diagnosis ran — running a diagnosis doesn't mean the
            # problem is actually fixed. If the underlying issue persists,
            # resolving here would make the collector raise a brand new
            # alert (and a brand new ticket) on its very next poll/health
            # cycle, looping forever. Resolution should come from the
            # collector confirming the condition cleared, or from a human
            # resolving the ticket in the UI.

            events.append({"type": "ticket_created", "ticketId": ticket["id"]})

        except Exception as e:
            events.append({"type": "error", "message": str(e)})

        for event in events:
            yield f"data: {json.dumps(event)}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@bp.post("/run-stream/<alert_id>")
def run_diagnostic_stream(alert_id):
    """True streaming SSE — yields each token as it arrives from Claude."""
    alert = store.get_alert(alert_id)
    if not alert or not access.can_see_alert(alert):
        return jsonify({"error": "Alert not found"}), 404

    device = store.get_device(alert.get("device_id", "")) or store.get_device_by_name(alert["device_name"])
    if not device:
        return jsonify({"error": f"Device {alert['device_name']} not found"}), 404

    # Capture broadcast before entering the generator/thread — current_app is
    # a request-context proxy and is not accessible from background threads
    broadcast = current_app.config["broadcast"]

    def generate():
        import queue, threading

        q = queue.Queue()

        def on_stream(data):
            q.put(data)

        def worker():
            try:
                result = run_diagnostic(device, alert, on_stream)
                _log_diagnosis(device, alert, result, broadcast)

                # A ticket for this alert already exists (auto-created the
                # instant the alert fired) — update it with the diagnosis
                # instead of creating a second ticket.
                ticket = store.get_open_ticket_for_alert(alert["id"])

                # Otherwise, check the Incident Engine: if this alert was
                # correlated into an incident that already has a ticket,
                # attach this diagnosis there instead of opening a duplicate.
                incident_id = alert.get("incident_id")
                if not ticket and incident_id:
                    incident = store.get_incident(incident_id)
                    if incident and incident.get("ticket_id"):
                        ticket = store.get_ticket(incident["ticket_id"])

                if ticket:
                    store.update_ticket(ticket["id"], {
                        "status":        "in-progress",
                        "rca_summary":   result["rca"],
                        "fix_applied":   "\n---\n".join(result["fix_blocks"]),
                        "ai_confidence": result["confidence"],
                        "raw_diag":      result["full_response"],
                        "auto_remediated": bool(result.get("remediated")),
                    })
                    ticket = store.get_ticket(ticket["id"])
                else:
                    # Fallback for edge cases (e.g. ticket was somehow never
                    # created) — create one now so diagnosis isn't lost.
                    ticket = store.add_ticket({
                        "alert_id": alert["id"],
                        "title": f"{device['name']} — {alert['type']}",
                        "device_name": device["name"],
                        "device_id": device["id"],
                        "severity": alert["severity"],
                        "status": "in-progress",
                        "description": alert.get("description", ""),
                        "rca_summary": result["rca"],
                        "fix_applied": "\n---\n".join(result["fix_blocks"]),
                        "ai_confidence": result["confidence"],
                        "raw_diag": result["full_response"],
                    })
                    if incident_id:
                        store.set_incident_ticket(incident_id, ticket["id"])
                    store.update_ticket(ticket["id"], {"auto_remediated": bool(result.get("remediated"))})
                    ticket = store.get_ticket(ticket["id"])

                broadcast("ticket:updated", {"id": ticket["id"], "device": device["name"]})
                notifier.notify("diagnosed", ticket)
                ticket = _auto_resolve_after_diagnosis(ticket, alert, broadcast)

                # NOTE: deliberately NOT auto-resolving the alert here —
                # see the matching note in the SSE branch above for why.

                q.put({"type": "ticket_created", "ticketId": ticket["id"]})
            except Exception as e:
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)  # sentinel

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        while True:
            item = q.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@bp.post("/<session_id>/chat")
def chat(session_id):
    """Follow-up chat in an existing diagnostic session."""
    message = (request.json or {}).get("message")
    if not message:
        return jsonify({"error": "message is required"}), 400
    if not _session_visible(session_id):
        return jsonify({"error": "Session not found"}), 404

    def generate():
        import queue, threading
        q = queue.Queue()

        def on_stream(data):
            q.put(data)

        def worker():
            try:
                continue_chat(session_id, message, on_stream)
            except Exception as e:
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        while True:
            item = q.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@bp.post("/apply-fix")
def apply_fix():
    """Apply remediation commands to a real device."""
    data = request.json or {}
    device_id = data.get("deviceId")
    commands = data.get("commands", [])

    if not device_id or not commands:
        return jsonify({"error": "deviceId and commands[] are required"}), 400
    problem = hardening.validate_fix_commands(commands)
    if problem:
        return jsonify({"error": problem}), 400

    device = store.get_device(device_id)
    if not device:
        return jsonify({"error": "Device not found"}), 404
    if not device.get("ssh_user"):
        return jsonify({"error": "Device has no SSH credentials"}), 400

    try:
        output = apply_remediation(device, commands)
        current_app.config["broadcast"]("fix:applied", {"deviceId": device_id, "device": device["name"]})
        return jsonify({"success": True, "output": output})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.get("/session/<session_id>")
def get_session(session_id):
    session = store.get_diag_session(session_id)
    if not session or not _session_visible(session_id):
        return jsonify({"error": "Session not found"}), 404
    return jsonify(session)