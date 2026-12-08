"""
Team-based visibility ("who may see which issue").

Every dashboard login is linked to a team member by e-mail: the login name of a team member is
their e-mail address (Admin -> Team members -> "create dashboard login"), and the Users table
(Settings -> Users) gives that e-mail a team (Hardware, Optical, Routing, ...).

    login role admin                     -> sees everything
    team member of team X (operator)     -> sees ONLY issues of domain X (tickets, alarms, incidents,
                                            logs, live updates, mail/routing history)
    Manager / Admin team                 -> sees everything (they own / escalate every domain)
    operator that is not linked to a team-> sees NO issues (deny by default)
    viewer not linked to a team          -> sees everything, read only (e.g. a NOC wall screen);
                                            set TEAM_SCOPE_VIEWERS=true to hide issues from them too

The domain of a ticket is decided in ONE place (services.ownership.ticket_domain), the same one
that picks the team that is e-mailed, so "the team that gets the e-mail" and "the team that can
see it" can never disagree.  Anything this module cannot classify is hidden from scoped users.
"""
import os
from typing import Iterable, Optional

from flask import g, has_request_context

import models
import store

TEAM_DOMAINS = frozenset({"Hardware", "Optical", "Interface", "Routing", "Security", "Config",
                          "Performance", "Connectivity"})
_ALL_ROLES = frozenset({"Manager", "Admin"})            # owner / escalation contacts: no team


def _enabled() -> bool:
    return os.getenv("AUTH_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def _viewers_scoped() -> bool:
    return os.getenv("TEAM_SCOPE_VIEWERS", "false").strip().lower() in ("1", "true", "yes", "on")


# ── who is asking, and what may they see ─────────────────────────────────────
def scope_for(username: str, role: str) -> Optional[frozenset]:
    """None = unrestricted.  Otherwise the set of domains this login may see (possibly empty)."""
    if not _enabled() or role == "admin":
        return None
    contact = None
    if username:
        name = username.strip().lower()
        for u in models.User.query.all():
            if (u.email or "").strip().lower() == name:
                contact = u
                break
    if contact is not None:
        if contact.role in TEAM_DOMAINS:
            return frozenset({contact.role})
        if contact.role in _ALL_ROLES:
            return None
        return frozenset()                               # legacy role with no team: nothing
    if role == "viewer" and not _viewers_scoped():
        return None
    return frozenset()                                   # operator (or scoped viewer) with no team


def current_scope() -> Optional[frozenset]:
    """Scope of the request being served (cached for the request)."""
    if not has_request_context():
        return None
    if "scope" not in g:
        u = getattr(g, "user", None) or {}
        g.scope = scope_for(u.get("username", ""), u.get("role", ""))
    return g.scope


def is_restricted() -> bool:
    return current_scope() is not None


# ── classification (same rule that routes the e-mail) ────────────────────────
def ticket_domain(ticket: dict) -> str:
    from services import ownership
    return ownership.ticket_domain(ticket)


def alert_domain(alert: dict) -> str:
    from services import ownership
    t = store.ticket_for_alert(alert)
    if t:
        return ownership.ticket_domain(t)
    return ownership.categorize(" ".join(str(alert.get(k) or "") for k in ("type", "subtype", "description")))


def _ok(scope: Optional[frozenset], domain: str) -> bool:
    return scope is None or domain in scope


# ── checks used by the routes ────────────────────────────────────────────────
def can_see_ticket(ticket: Optional[dict], scope="__req__") -> bool:
    scope = current_scope() if scope == "__req__" else scope
    if scope is None:
        return True
    return bool(ticket) and _ok(scope, ticket_domain(ticket))


def can_see_alert(alert: Optional[dict], scope="__req__") -> bool:
    scope = current_scope() if scope == "__req__" else scope
    if scope is None:
        return True
    return bool(alert) and _ok(scope, alert_domain(alert))


def can_see_incident(inc: Optional[dict], scope="__req__") -> bool:
    scope = current_scope() if scope == "__req__" else scope
    if scope is None:
        return True
    if not inc:
        return False
    t = store.get_ticket(inc.get("ticket_id") or "")
    if t:
        return can_see_ticket(t, scope)
    for aid in inc.get("alert_ids") or []:
        a = store.get_alert(aid)
        if a:
            return can_see_alert(a, scope)
    return False


def filter_tickets(tickets: Iterable[dict]) -> list:
    scope = current_scope()
    return list(tickets) if scope is None else [t for t in tickets if _ok(scope, ticket_domain(t))]


def filter_alerts(alerts: Iterable[dict]) -> list:
    scope = current_scope()
    return list(alerts) if scope is None else [a for a in alerts if _ok(scope, alert_domain(a))]


def filter_incidents(incs: Iterable[dict]) -> list:
    scope = current_scope()
    return list(incs) if scope is None else [i for i in incs if can_see_incident(i, scope)]


def domain_label_ok(domain: str) -> bool:
    return _ok(current_scope(), domain)


# ── live stream (SSE) ────────────────────────────────────────────────────────
# Device-level telemetry that carries no ticket / alarm content.
_DEVICE_EVENTS = frozenset({"device:status", "device_deleted", "interfaces:update", "optical:update",
                            "optical:otdr"})
_DOMAIN_EVENTS = {"drift:detected": "Config"}


def event_visible(scope: Optional[frozenset], event_type: str, data) -> bool:
    """May a client with this scope receive this live event?  Unknown events are hidden."""
    if scope is None or event_type in _DEVICE_EVENTS:
        return True
    if event_type in _DOMAIN_EVENTS:
        return _ok(scope, _DOMAIN_EVENTS[event_type])
    if not isinstance(data, dict):
        return False
    if event_type.startswith("ticket:"):
        return can_see_ticket(store.get_ticket(data.get("id") or ""), scope)
    if event_type in ("alert:new", "alert:updated"):
        return can_see_alert(data if data.get("type") else store.get_alert(data.get("id") or ""), scope)
    if event_type == "alert:resolved":
        return can_see_alert(store.get_alert(data.get("id") or ""), scope)
    if event_type == "log:entry":
        aid = data.get("alertId")
        return can_see_alert(store.get_alert(aid), scope) if aid else False
    return False
