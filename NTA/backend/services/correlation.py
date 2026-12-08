"""
Correlation Engine — the "Correlation Engine" box in the architecture
diagram, sitting between the collectors (poller, health, traps, syslog,
drift) and the Incident Engine / ticketing.

Every alert-raising call site now goes through `raise_alert()` here instead
of calling `store.add_alert()` directly. This is the single choke point
where we decide: does this alert belong to an already-open incident, or
does it start a new one?

Correlation rules (kept intentionally simple — a first pass, not a full
CEP engine):
  1. Same device, still-open incident, within CORRELATION_WINDOW_SECONDS
     -> join it (e.g. a device flaps Link Down then Interface Errors
     minutes later: one incident, not two).
  2. A different alert type on an LLDP-adjacent device (per services/
     topology.py's discovered edges), within the window -> join it too
     (e.g. Link Down on switch A and BGP Session Down on its directly
     connected neighbor B are very likely the same root cause).
  3. Otherwise -> open a new incident.

A ticket is created per *incident*, not per alert (see services/
diagnostics.py's create_ticket_for_incident), so correlated alerts produce
one actionable item instead of flooding NetFault Monitor with duplicates.
"""
import threading
from datetime import datetime, timedelta

import store
from services import notifier, settings, alert_policy


# One alert at a time through de-dupe -> incident -> ticket. The poller, health
# loop, trap/syslog listeners and API calls all run on different threads; without
# this two of them could both see "no open ticket" for the same issue and each
# create one.
_raise_lock = threading.RLock()


def _within_window(incident: dict) -> bool:
    """Measured from the incident's LAST activity, not its creation time —
    otherwise a still-open incident stops absorbing related alerts after
    5 minutes and the next one opens a duplicate ticket."""
    try:
        last = datetime.fromisoformat(incident.get("updated_at") or incident["created_at"])
    except Exception:
        return False
    window = settings.get("correlation_window_seconds")
    return datetime.utcnow() - last <= timedelta(seconds=window)


def _has_open_ticket(inc: dict) -> bool:
    """An incident can only absorb a new alarm while its ticket is still
    open. Joining one whose ticket is resolved (or missing) is how an alarm
    ended up with no ticket the operator could see."""
    t = store.get_ticket(inc.get("ticket_id")) if inc.get("ticket_id") else None
    return bool(t) and t["status"] != "resolved"


def _find_incident_for(alert: dict):
    if settings.get("ticket_per_alarm"):
        return None                     # every alarm is its own incident -> its own ticket
    device_id = alert["device_id"]
    related_ids = {device_id} | store.get_neighbor_device_ids(device_id)

    candidates = [
        inc for inc in store.get_open_incidents_for_devices(related_ids)
        if _within_window(inc) and _has_open_ticket(inc)
    ]
    if not candidates:
        return None
    # Prefer an incident already covering this exact device over one that
    # only matches via an LLDP-adjacent neighbor.
    same_device = [inc for inc in candidates if device_id in inc["device_ids"]]
    return (same_device or candidates)[0]


def _ticket_for(alert: dict):
    """The ticket behind an alert: via its incident, else opened for it."""
    inc = store.get_incident(alert["incident_id"]) if alert.get("incident_id") else None
    if inc and inc.get("ticket_id"):
        return store.get_ticket(inc["ticket_id"])
    return next((t for t in store.get_all_tickets() if t.get("alert_id") == alert["id"]), None)


def _suppressed_result(data: dict, reason: str) -> dict:
    """What callers get back for a dropped alert: same shape as an alert, but with
    no id and ``suppressed=True`` — nothing was stored, ticketed or notified."""
    return {**data, "id": None, "incident_id": None, "status": "suppressed",
            "suppressed": True, "suppressed_reason": reason}


def raise_alert(data: dict) -> dict:
    # Policy gate: the one place every collector passes through. A suppressed type
    # never becomes an alarm, incident, ticket, email, Teams post or SMS.
    device = store.get_device(data.get("device_id")) if data.get("device_id") else None
    reason = alert_policy.check(data.get("type", ""), data.get("subtype", ""), device)
    if reason:
        alert_policy.note(data.get("device_name", ""), data.get("type", ""), reason)
        return _suppressed_result(data, reason)
    with _raise_lock:
        return _raise_alert_locked(data)


def _raise_alert_locked(data: dict) -> dict:
    """Drop-in replacement for store.add_alert() that also runs
    correlation. Returns the created alert dict (unchanged shape, so
    existing call sites don't need any other changes).

    This is also where the rest of the pipeline diagram happens for every
    collector (SNMP trap, gNMI/SNMP polling, health checks): once an alert
    opens a *new* incident, a ticket is created in the store and an
    email/Teams notification is fired immediately — matching

        Check threshold -> Create Ticket in Database -> Dashboard + Grafana + Email/Teams Alert

    A correlated alert that joins an *existing* incident does not spawn a
    second ticket or a second notification; it's the same actionable item.
    """
    # ── De-duplication: the SAME issue raised again ────────────────────────
    # Identity = device + type + subtype + interface (store.alert_fingerprint).
    fingerprint = store.alert_fingerprint(data)

    # (a) Still open -> don't create another alert or ticket; just count it.
    open_alert = store.find_open_alert_by_fingerprint(fingerprint)
    if open_alert:
        ticket = _ticket_for(open_alert)
        if ticket:
            store.record_ticket_occurrence(ticket["id"])
        return {**open_alert, "duplicate": True}

    # (b) Recently resolved (link flap) -> reopen the old ticket instead of
    #     opening a new one. The new alert joins the old ticket's incident.
    reopen_window = settings.get("reopen_window_seconds")
    old_ticket = (store.find_ticket_by_fingerprint(fingerprint, reopen_window)
                  if reopen_window else store.find_ticket_by_fingerprint(fingerprint))
    if old_ticket:
        was_resolved = old_ticket["status"] == "resolved"
        alert = store.add_alert(data)
        incident = next((i for i in store.get_all_incidents(include_resolved=True)
                         if i.get("ticket_id") == old_ticket["id"]), None)
        if was_resolved:
            store.reopen_ticket(old_ticket["id"], revive_alert=False)
        else:
            # Ticket is still open but its alert had been cleared: same issue.
            store.record_ticket_occurrence(old_ticket["id"])
        if incident:
            store.add_alert_to_incident(incident["id"], alert)
            store.set_alert_incident(alert["id"], incident["id"])
        # The ticket now points at the fresh alert (Issues page row).
        store.update_ticket(old_ticket["id"], {"alert_id": alert["id"]})
        if was_resolved and settings.get("notify_on_reopen"):
            try:
                notifier.notify("ticket_reopened", store.get_ticket(old_ticket["id"]))
            except Exception as e:
                print(f"[CORRELATION] Reopen notification failed for {old_ticket['id']}: {e}")
        return alert

    alert = store.add_alert(data)
    _attach(alert, fingerprint)
    return alert


_SEV_RANK = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}


def _attach(alert: dict, fingerprint: str):
    """Put an alarm into an open incident, or open a new incident + ticket."""
    incident = _find_incident_for(alert)
    is_new_incident = incident is None
    if is_new_incident:
        incident = store.create_incident(alert)
    else:
        store.add_alert_to_incident(incident["id"], alert)

    store.set_alert_incident(alert["id"], incident["id"])

    if is_new_incident:
        ticket = store.add_ticket({
            "alert_id":    alert["id"],
            "title":       incident["title"],
            "device_name": alert["device_name"],
            "device_id":   alert["device_id"],
            "severity":    alert["severity"],
            "status":      "open",
            "description": alert["description"],
            "fingerprint": fingerprint,
        })
        store.set_incident_ticket(incident["id"], ticket["id"])
        try:
            notifier.notify("ticket_created", ticket)
        except Exception as e:
            # Notification failure must never block ticket creation.
            print(f"[CORRELATION] Notification failed for ticket {ticket['id']}: {e}")
    else:
        # Joined an existing ticket: keep it current so the Tickets page
        # reflects the new alarm (worse severity, fresh activity time).
        ticket = store.get_ticket(incident["ticket_id"])
        if ticket:
            fields = {"last_seen_at": datetime.utcnow().isoformat()}
            if _SEV_RANK.get(alert["severity"], 9) < _SEV_RANK.get(ticket["severity"], 9):
                fields["severity"] = alert["severity"]
            store.update_ticket(ticket["id"], fields)


def ensure_tickets() -> int:
    """Safety net: every active alarm must sit under an OPEN ticket. Repairs
    alarms stranded by older versions (grouped into an incident whose ticket
    was already resolved). With `ticket_per_alarm` on, an alarm that only shares
    ANOTHER alarm's ticket is given its own ticket + assignee. Idempotent and
    cheap; returns how many were fixed."""
    fixed = 0
    per_alarm = bool(settings.get("ticket_per_alarm"))
    with _raise_lock:
        for alert in sorted(store.get_all_alerts(), key=lambda a: a["triggered_at"]):
            if alert.get("status") == "resolved":
                continue
            t = store.ticket_for_alert(alert)
            if t and t["status"] != "resolved":
                if not (per_alarm and t.get("alert_id") != alert["id"]):
                    continue
                store.detach_alert_from_incident(alert["id"])        # it was riding on someone else's ticket
            _attach(alert, store.alert_fingerprint(alert))
            fixed += 1
    if fixed and per_alarm:
        try:
            from services import ownership
            ownership.assign_unassigned()
        except Exception as e:
            print(f"[CORRELATION] auto-assign after repair failed: {e}")
    if fixed:
        print(f"[CORRELATION] Repaired {fixed} alarm(s) that had no open ticket")
    return fixed


def purge_suppressed() -> dict:
    """Close what the policy now forbids: open tickets/alarms of a suppressed type
    that were created before the rule existed (e.g. stored in the database).

    * Tickets are RESOLVED with a note (not hard-deleted). As everywhere in this app,
      a resolved ticket's SQL row is dropped (the SQL table only holds open tickets).
    * A ticket whose live incident also holds a non-suppressed alarm is left alone —
      a real fault must not be hidden because a noisy one joined the same incident.
    * Only tickets/alarms are touched. Users, devices, settings and routing state are not.
    Safe to call repeatedly (startup, and after the policy is edited).
    """
    closed_tickets, closed_alerts = 0, 0
    with _raise_lock:
        # Tickets first (so each gets its explanatory note), then any stray alarms.
        for t in list(store.get_all_tickets()):
            if t.get("status") == "resolved":
                continue
            dev = store.get_device(t.get("device_id")) or store.get_device_by_name(t.get("device_name"))
            if not alert_policy.check_ticket(t, dev):
                continue
            # Keep the ticket if a live, non-suppressed alarm still sits under it.
            keep = False
            for inc in store.get_all_incidents(include_resolved=False):
                if inc.get("ticket_id") != t["id"]:
                    continue
                for aid in inc.get("alert_ids", []):
                    a = store.get_alert(aid)
                    if a and a.get("status") != "resolved" and not alert_policy.check(
                            a.get("type", ""), a.get("subtype", ""), dev):
                        keep = True
            if keep:
                continue
            note = "Auto-closed: this alert type is suppressed by the alert policy (non-production / simulated device)."
            store.update_ticket(t["id"], {"notes": ((t.get("notes") or "") + "\n" + note).strip()})
            store.resolve_ticket(t["id"])
            closed_tickets += 1
        for alert in list(store.get_all_alerts()):
            dev = store.get_device(alert.get("device_id"))
            if alert_policy.check(alert.get("type", ""), alert.get("subtype", ""), dev):
                try:
                    store.resolve_alert(alert["id"])
                    closed_alerts += 1
                except Exception as e:
                    print(f"[POLICY] could not resolve alert {alert.get('id')}: {e}")

    if closed_tickets or closed_alerts:
        print(f"[POLICY] Closed {closed_tickets} ticket(s) and {closed_alerts} alarm(s) of suppressed alert types")
    return {"closed_tickets": closed_tickets, "closed_alerts": closed_alerts}
