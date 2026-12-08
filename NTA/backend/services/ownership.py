"""
Device ownership, domain teams, round-robin assignment and escalation.

  alert -> ticket -> classified into a DOMAIN (Optical, Hardware, Routing, ...)
    -> the TEAM for that domain is every user whose ROLE is that domain (add a
       user with role "Hardware" and they are in the Hardware team). The team is
       a line ordered by when people were added: each NEW ticket is emailed to
       the NEXT person; when everybody has had a turn it starts again from the
       first. (Switch off in the policy to email the whole team at once.)
    -> the device OWNER (same person for every device, or different per
       device) gets a separate FYI email saying who the issue was assigned to
    -> nobody acknowledges within the severity's SLA  -> owner is asked to act
       (escalation level 1)
    -> still nobody after SLA x multiplier            -> escalation contact
       (owner's manager / duty head, level 2)
    -> resolved / reopened tickets go back to the SAME person who had it.

Who is emailed for a domain, in order of priority:
    1. the domain team = users with that role (rotated across ALL devices —
       nobody is pinned to a specific device)
    2. the device owner, then the default owner
The device owner always gets their own "FYI: assigned to <person>" email.

Acknowledging is one click from the email (tokenised link) or by moving the
ticket to In progress in the dashboard.

If nobody is configured for a device, this module does nothing and the old
behaviour (one SMTP_TO list) still applies.

Data: instance/ownership.json  (who owns what + policy)
      instance/rotation.json   (who is next in each team's line)
      instance/ticket_routing.json (per-ticket: recipients, ack, escalation log, every mail sent — kept 90 days after resolve)
"""
import html as _html
import json
import os
import re
import secrets
import threading
from datetime import datetime, timedelta

import store
from services import notifier, sms

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "instance")
_CFG_PATH = os.path.join(_DIR, "ownership.json")
_ROUTING_PATH = os.path.join(_DIR, "ticket_routing.json")
_ROTATION_PATH = os.path.join(_DIR, "rotation.json")
_lock = threading.RLock()

# Domain key -> label. Keys match the categories the Issues page shows.
DOMAINS = {
    "Optical":      "Optical & fibre",
    "Routing":      "Routing (BGP / OSPF)",
    "Interface":    "Interface & links",
    "Hardware":     "Hardware & environment",
    "Security":     "Security",
    "Config":       "Configuration",
    "Performance":  "Performance",
    "Connectivity": "Reachability / mgmt",
    "Other":        "Other",
}
SEVERITIES = ("P1", "P2", "P3", "P4")

# Same order/regexes as frontend utils/categories.js (first match wins).
_CATEGORY_RES = [
    ("Security",     r"security|authenticat|auth fail|login|unauthori[sz]ed|permission denied|intrusion|attack|brute|\bacl\b|password|certificate|malicious|breach"),
    ("Optical",      r"optic|fib(?:re|er)|otdr|transceiver|\bsfp\b|\blos\b|loss of signal|\bdbm\b"),
    ("Config",       r"config(?:uration)? drift|configuration|compliance|baseline"),
    ("Hardware",     r"environmental|\bfan\b|power supply|\bpsu\b|temperature|thermal|hardware|line ?card|chassis|voltage|disk|battery"),
    ("Routing",      r"\bbgp\b|\bospf\b|\bis-?is\b|\beigrp\b|\bbfd\b|routing|route |neighbou?r|adjacen"),
    ("Performance",  r"\bcpu\b|memory|bandwidth|utili[sz]ation|latency|packet loss|throughput|congestion"),
    ("Interface",    r"interface|link down|link up|\bcrc\b|flap|errors?\b|\bport\b|duplex"),
    ("Connectivity", r"unreachable|\bssh\b|\bsnmp\b|\bicmp\b|\bping\b|reachab|timeout|not responding"),
]
_CATEGORY_RES = [(n, re.compile(rx, re.I)) for n, rx in _CATEGORY_RES]


def categorize(text: str) -> str:
    for name, rx in _CATEGORY_RES:
        if rx.search(text or ""):
            return name
    return "Other"


def ticket_domain(ticket: dict) -> str:
    alert = store.get_alert(ticket.get("alert_id") or "") or {}
    text = " ".join(str(x or "") for x in (alert.get("type"), alert.get("subtype"),
                                           ticket.get("title"), ticket.get("description")))
    return categorize(text)


# ── config (who owns what) ─────────────────────────────────────────────────────
def _default_cfg():
    return {
        "policy": {
            "cc_owner_severities": ["P1", "P2", "P3", "P4"],
            "ack_minutes": {"P1": 15, "P2": 30, "P3": 240, "P4": 1440},
            "escalate_to_owner": True,
            "second_escalation_multiplier": 2,
            "notify_resolution": True,
            "rotate_teams": True,
        },
        "default": {"owner": None, "escalation": None, "domains": {}},
        "devices": {},
    }


def load_config() -> dict:
    cfg = _default_cfg()
    with _lock:
        try:
            with open(_CFG_PATH) as f:
                saved = json.load(f)
            cfg["policy"].update(saved.get("policy") or {})
            cfg["default"].update(saved.get("default") or {})
            cfg["devices"] = saved.get("devices") or {}
        except (OSError, ValueError):
            pass
    return cfg


def _users() -> dict:
    """id -> {id, username, email, role}"""
    app = getattr(store, "_flask_app", None)
    if app is None:
        return {}
    import models
    with app.app_context():
        return {u.id: u.to_dict() for u in models.User.query.all()}


def _norm_ref(v, users):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if v in users else None


def _norm_entry(e, users):
    e = e or {}
    domains = {}
    for dom, val in (e.get("domains") or {}).items():
        if dom not in DOMAINS:
            continue
        vals = val if isinstance(val, list) else [val]
        ids = [i for i in (_norm_ref(v, users) for v in vals) if i]
        if ids:
            domains[dom] = list(dict.fromkeys(ids))
    return {"owner": _norm_ref(e.get("owner"), users), "escalation": _norm_ref(e.get("escalation"), users), "domains": domains}


def save_config(data: dict) -> dict:
    """Validate + persist. Raises ValueError with a message for the UI."""
    users = _users()
    cfg = _default_cfg()
    p = (data or {}).get("policy") or {}
    sev = [s for s in (p.get("cc_owner_severities", cfg["policy"]["cc_owner_severities"]) or []) if s in SEVERITIES]
    cfg["policy"]["cc_owner_severities"] = sev
    for s_ in SEVERITIES:
        try:
            m = int((p.get("ack_minutes") or {}).get(s_, cfg["policy"]["ack_minutes"][s_]))
        except (TypeError, ValueError):
            raise ValueError(f"Acknowledge time for {s_} must be a whole number of minutes")
        if not 1 <= m <= 10080:
            raise ValueError(f"Acknowledge time for {s_} must be between 1 minute and 7 days")
        cfg["policy"]["ack_minutes"][s_] = m
    try:
        mult = float(p.get("second_escalation_multiplier", 2))
    except (TypeError, ValueError):
        raise ValueError("Second escalation multiplier must be a number")
    if not 1 <= mult <= 10:
        raise ValueError("Second escalation multiplier must be between 1 and 10")
    cfg["policy"]["second_escalation_multiplier"] = mult
    cfg["policy"]["escalate_to_owner"] = bool(p.get("escalate_to_owner", True))
    cfg["policy"]["notify_resolution"] = bool(p.get("notify_resolution", True))
    cfg["policy"]["rotate_teams"] = bool(p.get("rotate_teams", True))

    cfg["default"] = _norm_entry((data or {}).get("default"), users)
    known = {d["id"] for d in store.get_all_devices()}
    for did, entry in ((data or {}).get("devices") or {}).items():
        if did in known:
            e = _norm_entry(entry, users)
            e["domains"] = {}                      # no per-device specialists any more; teams come from roles
            if e["owner"] or e["escalation"]:
                cfg["devices"][did] = e
    with _lock:
        os.makedirs(_DIR, exist_ok=True)
        with open(_CFG_PATH, "w") as f:
            json.dump(cfg, f, indent=2)
    return cfg


def is_configured() -> bool:
    cfg = load_config()
    return bool(cfg["default"]["owner"] or cfg["default"]["domains"] or cfg["devices"])


# ── rotation: who is next in a team's line ────────────────────────────────────
_rot: dict = {}
_rot_loaded = False


def _load_rotation():
    global _rot_loaded
    if _rot_loaded:
        return
    _rot_loaded = True
    try:
        with open(_ROTATION_PATH) as f:
            _rot.update(json.load(f))
    except (OSError, ValueError):
        pass


def _pick(key: str, ids: list, advance: bool) -> int:
    """The next person in the line after whoever was served last. Wraps to the
    first person once everyone has had a turn. `advance=False` only looks."""
    with _lock:
        _load_rotation()
        try:
            chosen = ids[(ids.index(_rot.get(key)) + 1) % len(ids)]
        except ValueError:                       # nobody served yet / last person was removed
            chosen = ids[0]
        if advance:
            _rot[key] = chosen
            os.makedirs(_DIR, exist_ok=True)
            with open(_ROTATION_PATH, "w") as f:
                json.dump(_rot, f, indent=1)
        return chosen


def role_team(domain: str, users: dict) -> list:
    """User ids whose role is this domain, in the order they were added."""
    return sorted(u["id"] for u in users.values() if u.get("role") == domain)


def _team_ids(val, users) -> list:
    vals = val if isinstance(val, list) else [val]
    return [i for i in dict.fromkeys(vals) if i in users]


def rotation_status() -> dict:
    """domain -> id of the person who will get the NEXT ticket (default teams)."""
    cfg, users = load_config(), _users()
    out = {}
    for dom in DOMAINS:
        ids = role_team(dom, users) or _team_ids((cfg["default"].get("domains") or {}).get(dom), users)
        if ids:
            out[dom] = _pick(f"default:{dom}", ids, False) if len(ids) > 1 else ids[0]
    return out


def resolve(device_id: str, domain: str, severity: str, advance: bool = False) -> dict:
    """Who gets this issue? -> {to, cc, team, rotating, owner, escalation, sla_minutes, ...}
    (people are user dicts).

    `team` is everyone who could take it; `to` is who is actually emailed — with
    rotation on, just the next person in the team's line. `advance=True` records
    that this person took their turn (only when a NEW ticket is assigned);
    previews and escalations leave the line untouched. `to` is empty when
    nobody is configured."""
    cfg, users = load_config(), _users()
    pol = cfg["policy"]
    dev = cfg["devices"].get(device_id) or {}
    dflt = cfg["default"]
    owner_id = dev.get("owner") or dflt.get("owner")
    esc_id = dev.get("escalation") or dflt.get("escalation")

    scope, source = None, ""
    # members of the role (rotated for every device), else (older setups) a hand-made default list
    ids = role_team(domain, users) or _team_ids((dflt.get("domains") or {}).get(domain), users)
    if ids:
        scope, source = "default", "domain team"
    if not ids and owner_id in users:
        ids, source = [owner_id], ("device owner" if dev.get("owner") else "owner")

    team = [users[i] for i in ids]
    rotating = bool(scope and len(ids) > 1 and pol.get("rotate_teams", True))
    to = [users[_pick(f"{scope}:{domain}", ids, advance)]] if rotating else team

    sla = int(pol["ack_minutes"].get(severity, 240))
    return {"to": to, "team": team, "rotating": rotating, "owner": users.get(owner_id),
            "escalation": users.get(esc_id), "source": source,
            "cc_owner": severity in pol["cc_owner_severities"], "cc": _cc(users.get(owner_id), to, severity in pol["cc_owner_severities"]),
            "sla_minutes": sla, "sla2_minutes": int(sla * float(pol["second_escalation_multiplier"])),
            "escalate_to_owner": pol["escalate_to_owner"]}


def _cc(owner, to, wanted) -> list:
    """The owner is copied for visibility — unless they are already a recipient."""
    return [owner] if owner and wanted and owner["id"] not in {u["id"] for u in to} else []


def _retarget(r: dict, to: list) -> dict:
    """Same routing, different recipients (e.g. the person who already has the ticket)."""
    return {**r, "to": to, "cc": _cc(r["owner"], to, r["cc_owner"])}


def _assigned(rec: dict, fallback: list) -> list:
    """The person(s) this ticket was actually given to (survives restarts and renames)."""
    users = _users()
    found = [users[i] for i in (rec.get("to_ids") or []) if i in users]
    if not found and rec.get("to"):                       # records written before to_ids existed
        names = set(rec["to"])
        found = [u for u in users.values() if u["username"] in names]
    return found or fallback


# ── per-ticket routing log ─────────────────────────────────────────────────────
_routing: dict = {}
_loaded = False


def _load_routing():
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        with open(_ROUTING_PATH) as f:
            _routing.update(json.load(f))
    except (OSError, ValueError):
        pass


def _save_routing():
    cutoff = (datetime.utcnow() - timedelta(days=90)).isoformat()
    for k in [k for k, v in _routing.items() if v.get("resolved_at") and v["resolved_at"] < cutoff]:
        _routing.pop(k, None)
    os.makedirs(_DIR, exist_ok=True)
    with open(_ROUTING_PATH, "w") as f:
        json.dump(_routing, f, indent=1)


def get_routing(ticket_id):
    with _lock:
        _load_routing()
        return dict(_routing.get(ticket_id) or {})


def list_routing(limit=25):
    with _lock:
        _load_routing()
        rows = sorted(_routing.values(), key=lambda r: r.get("created_at", ""), reverse=True)[:limit]
    out = []
    for r in rows:
        t = store.get_ticket(r["ticket_id"]) or {}
        out.append({**{k: v for k, v in r.items() if k != "token"}, "ticket_status": t.get("status", "resolved"),
                    "title": t.get("title", r.get("title", ""))})
    return out


def _event(rec, kind, to, note="", cc=None, subject=""):
    """One line of the ticket's mail log: what was sent, from which address, to whom."""
    rec["events"].append({"at": datetime.utcnow().isoformat(), "kind": kind,
                          "from": notifier.sender_address(), "to": [u["email"] for u in to],
                          "cc": [u["email"] for u in (cc or [])], "subject": subject, "note": note})


def _public_url():
    return os.getenv("PUBLIC_URL", f"http://localhost:{os.getenv('FLASK_PORT', '5000')}").rstrip("/")


# ── email building ─────────────────────────────────────────────────────────────
_SEV_COLOR = {"P1": "#D93025", "P2": "#F29900", "P3": "#1A73E8", "P4": "#5F6368"}


_KIND_TITLE = {
    "assigned": ("🎯", "Ticket Assigned"), "assigned_owner": ("👁", "Ticket Assigned (owner copy)"),
    "reopened": ("🔁", "Ticket Reopened"), "reopened_owner": ("🔁", "Ticket Reopened (owner copy)"),
    "resolved": ("✅", "Ticket Resolved"), "resolved_owner": ("✅", "Ticket Resolved (owner copy)"),
    "escalated_l1": ("🚨", "Escalation L1 — not acknowledged"), "escalated_l2": ("🚨", "Escalation L2 — still not acknowledged"),
    "test": ("🧪", "Routing test"),
}
_BRAND = os.getenv("EMAIL_BRAND", "NetOps AI Agent")


def _local(dt_iso):
    """'2026-10-05 05:29:39 UTC (10:59 IST)' — local time is configurable (defaults to IST)."""
    try:
        dt = datetime.fromisoformat(str(dt_iso).replace("Z", ""))
    except Exception:
        return str(dt_iso or "—")
    off = int(os.getenv("DISPLAY_TZ_OFFSET_MINUTES", "330"))
    name = os.getenv("DISPLAY_TZ_NAME", "IST")
    out = dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    if off or name != "UTC":
        out += f" ({(dt + timedelta(minutes=off)).strftime('%H:%M')} {name})"
    return out


def _age(dt_iso):
    try:
        secs = int((datetime.utcnow() - datetime.fromisoformat(str(dt_iso).replace("Z", ""))).total_seconds())
    except Exception:
        return ""
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 172800:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} d ago"


def _guidance(ticket):
    """Impact / causes / first steps / safe show-commands for this issue (offline knowledge base)."""
    try:
        from services import advice
        dev = store.get_device(ticket.get("device_id")) if ticket.get("device_id") else None
        a = advice.describe({"type": str(ticket.get("title") or "").split("—")[-1].strip(),
                             "description": ticket.get("description") or ""}, dev)
        # only read-only commands go into an email people may copy/paste
        a["commands"] = [c for c in a["commands"] if c.strip().lower().startswith("show")][:4]
        return a, (dev or {}).get("ip", "")
    except Exception:
        return None, ""


def _compose(ticket, domain, r, rec, headline, kind_note="", ack=True, kind=""):
    sev = ticket.get("severity", "")
    ack_url = f"{_public_url()}/api/ownership/ack/{ticket['id']}?t={rec['token']}" if ack and rec.get("token") else ""
    who = ", ".join(u["username"] for u in r["to"]) or "team"
    owner = r["owner"]["username"] if r.get("owner") else "—"
    assigned = ", ".join(rec.get("to") or []) or who
    sla = r.get("sla_minutes")
    ack_by = _local((datetime.utcnow() + timedelta(minutes=int(sla))).isoformat()) if (ack_url and sla) else ""
    icon, title_txt = _KIND_TITLE.get(kind, ("📣", "Ticket update"))
    g, dev_ip = _guidance(ticket)
    device = ticket.get("device_name") or "—"
    device_disp = f"{device} ({dev_ip})" if dev_ip else device
    occ = int(ticket.get("occurrences") or 1)
    status = str(ticket.get("status") or "open").replace("_", " ").title()
    issue = ticket.get("title") or "—"
    details = ticket.get("description") or "—"

    # ── plain text ──
    lines = [f"Hello {who},", "", headline, "",
             f"Ticket:    {ticket.get('id')}   [{status}]",
             f"Device:    {device_disp}",
             f"Severity:  {sev}   Domain: {DOMAINS.get(domain, domain)}",
             f"Issue:     {issue}",
             f"Opened:    {_local(ticket.get('created_at'))} — {_age(ticket.get('created_at'))}"
             + (f"   (seen {occ}x)" if occ > 1 else ""),
             f"Assigned:  {assigned}    Owner: {owner}", "",
             "WHAT HAPPENED", details]
    if g:
        lines += ["", f"IMPACT: {g['impact']}", "", "LIKELY CAUSES"] + [f"  - {c}" for c in g["causes"][:3]]
        lines += ["", "FIRST STEPS"] + [f"  {i}. {x}" for i, x in enumerate(g["steps"][:4], 1)]
        if g["commands"]:
            lines += ["", f"QUICK CHECKS (read-only, on {device}):"] + [f"  {c}" for c in g["commands"]]
    if kind_note:
        lines += ["", kind_note]
    if ack_url:
        lines += ["", f"Acknowledge by {ack_by} ({sla} min) — one click, tells the team you own it:", ack_url]
    lines += ["", f"Open the dashboard: {_public_url()}", "", f"— {_BRAND}"]
    text = "\n".join(lines)

    # ── HTML (dark card, severity-coloured header) ──
    esc = _html.escape
    color = _SEV_COLOR.get(sev, "#5F6368")
    hdr = {"P1": "#A50013", "P2": "#B45F06", "P3": "#1A56B0", "P4": "#4A5160"}.get(sev, "#4A5160")
    if kind.startswith("resolved"):
        hdr = "#1E7B45"
    lab, val, mono = "padding:7px 14px 7px 0;color:#9AA3B5;font-size:13px;vertical-align:top;white-space:nowrap", \
        "padding:7px 0;color:#F1F3F8;font-size:14px;vertical-align:top", "font-family:Consolas,Menlo,monospace"

    def row(k, v, m=False):
        return f"<tr><td style='{lab}'>{k}</td><td style='{val};{mono if m else ''}'>{v}</td></tr>"

    badge = (f"<span style='background:{color};color:#fff;border-radius:4px;padding:2px 8px;font-weight:700;"
             f"font-size:12px'>{esc(sev)}</span>")
    rows = (row("Device", esc(device_disp), True) + row("Severity", badge + f"&nbsp; {esc(DOMAINS.get(domain, domain))}") +
            row("Issue", esc(issue), True) + row("Status", esc(status), True) +
            row("Opened", esc(_local(ticket.get("created_at"))) + f"<br><span style='color:#9AA3B5;font-size:12px'>"
                f"{esc(_age(ticket.get('created_at')))}" + (f" · seen {occ} times" if occ > 1 else "") + "</span>", True) +
            row("Assigned to", esc(assigned)) + row("Owner", esc(owner)))

    def box(label, inner):
        return (f"<div style='background:#3A4152;border-radius:8px;padding:14px 16px;margin:14px 0 0'>"
                f"<div style='color:#9AA3B5;font-size:12px;letter-spacing:1px;margin-bottom:6px'>{label}</div>"
                f"<div style='color:#F1F3F8;font-size:14px;line-height:1.5'>{inner}</div></div>")

    sections = box("WHAT HAPPENED", esc(details))
    if g:
        sections += box("IMPACT", esc(g["impact"]))
        sections += box("LIKELY CAUSES", "<ul style='margin:0;padding-left:18px'>" +
                        "".join(f"<li>{esc(c)}</li>" for c in g["causes"][:3]) + "</ul>")
        sections += box("FIRST STEPS", "<ol style='margin:0;padding-left:20px'>" +
                        "".join(f"<li>{esc(x)}</li>" for x in g["steps"][:4]) + "</ol>")
        if g["commands"]:
            sections += box(f"QUICK CHECKS · read-only · run on {esc(device)}",
                            f"<pre style='margin:0;{mono};font-size:13px;color:#BFE3C0;white-space:pre-wrap'>" +
                            esc("\n".join(g["commands"])) + "</pre>")
    if kind_note:
        sections += box("NOTE", esc(kind_note))
    button = ""
    if ack_url:
        button = (f"<div style='margin:18px 0 4px'><a href='{esc(ack_url)}' style='background:{color};color:#fff;"
                  f"padding:12px 22px;border-radius:6px;text-decoration:none;font-weight:700;display:inline-block'>"
                  f"✔ Acknowledge — I'm on it</a></div>"
                  f"<div style='color:#9AA3B5;font-size:12px;margin-top:6px'>Please acknowledge by {esc(ack_by)} "
                  f"({sla} min), or it escalates to the owner.</div>")
    html = (f"<div style='background:#454C5E;padding:22px 12px;font-family:Segoe UI,Arial,sans-serif'>"
            f"<div style='max-width:620px;margin:0 auto;background:#3F4659;border:1px solid #2F3647;border-radius:14px;overflow:hidden'>"
            f"<div style='background:{hdr};color:#fff;padding:18px 22px;font-size:20px;font-weight:700'>{icon} {esc(title_txt)} — {esc(str(ticket.get('id')))}</div>"
            f"<div style='padding:20px 22px'>"
            f"<p style='color:#F1F3F8;font-size:15px;line-height:1.5;margin:0 0 12px'>Hi {esc(who)}, {esc(headline[0].lower() + headline[1:] if headline else '')}</p>"
            f"<table style='border-collapse:collapse'>{rows}</table>{sections}{button}"
            f"<div style='margin-top:16px'><a href='{esc(_public_url())}' style='color:#8AB4F8'>Open the dashboard</a></div></div>"
            f"<div style='border-top:1px solid #2F3647;padding:12px 22px;color:#9AA3B5;font-size:12px'>"
            f"{esc(_BRAND)} · {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC</div></div></div>")
    return text, html


def _send(ticket, domain, r, rec, kind, subject_prefix, headline, kind_note="", to=None, cc=None, ack=True):
    to = to if to is not None else r["to"]
    cc = cc if cc is not None else r["cc"]
    if not to:
        return False
    text, html = _compose(ticket, domain, {**r, "to": to}, rec, headline, kind_note, ack, kind)
    title = str(ticket.get("title") or "")
    if ticket.get("device_name") and ticket["device_name"] not in title:
        title = f"{ticket['device_name']} — {title}"
    subject = f"{subject_prefix}[{ticket.get('severity')}][{domain}] {title} ({ticket.get('id')})"
    ok, err = notifier.send_mail([u["email"] for u in to], [u["email"] for u in cc], subject, text, html)
    _event(rec, kind if ok else f"{kind}_failed", to, "" if ok else err, cc=cc, subject=subject)
    print(f"[OWNERSHIP] {'✉' if ok else '✗'} {kind} {ticket['id']} -> {[u['email'] for u in to]} cc {[u['email'] for u in cc]}" + ("" if ok else f" ({err})"))
    _sms_alert(ticket, rec, kind, to, headline, ack)       # also text anyone who has a phone number saved
    return ok


# Which mails are also sent as SMS. Resolved / test mails are not worth a text.
_SMS_KINDS = {"assigned", "assigned_owner", "reopened", "reopened_owner", "escalated_l1", "escalated_l2"}


def _sms_alert(ticket, rec, kind, to, headline, ack):
    """Text the people this mail went to who have a mobile number saved (it is optional; no number =
    email only). The result is logged on the ticket as its own line; a failed SMS never changes the
    email result, and a missing / unconfigured provider is simply skipped."""
    if kind not in _SMS_KINDS or not sms.configured():
        return
    done = {n for e in rec["events"] if e["kind"] == f"{kind}_sms" for n in e["to"]}     # a Retry must not text twice
    people = [u for u in to if (u.get("phone") or "").strip() and u["phone"] not in done]
    if not people:
        return
    title = " ".join(str(ticket.get("title") or "").split())[:70]
    link = ""
    if ack and rec.get("token") and (os.getenv("PUBLIC_URL") or "").strip():       # a localhost link is no use on a phone
        link = f"{_public_url()}/api/ownership/ack/{ticket['id']}?t={rec['token']}"
    fields = {"severity": ticket.get("severity"), "device": ticket.get("device_name"), "title": title,
              "id": ticket.get("id"), "domain": DOMAINS.get(rec.get("domain"), rec.get("domain")),
              "headline": headline, "link": link, "event": kind}
    if ticket.get("device_name") and ticket["device_name"] not in title and "{device}" not in (os.getenv("SMS_TEMPLATE") or ""):
        fields["title"] = f"{ticket['device_name']} {title}"        # default wording has no {device}; keep the device visible
    text = sms.build_text(fields)
    sent, failed = sms.send_sms([u["phone"] for u in people], text, fields)
    now = datetime.utcnow().isoformat()
    for numbers, k, note in ((sent, f"{kind}_sms", ""), ([n for n, _ in failed], f"{kind}_sms_failed", failed[0][1] if failed else "")):
        if numbers:
            rec["events"].append({"at": now, "kind": k, "channel": "sms", "from": "SMS", "to": numbers,
                                  "cc": [], "subject": " ".join(text.split())[:sms.MAX_LEN], "note": note})
    print(f"[OWNERSHIP] 📱 {kind} {ticket['id']} sms sent {sent} failed {[n for n, _ in failed]}")


def _send_both(ticket, domain, r, rec, kind, prefix, headline, owner_headline, kind_note="", ack=True):
    """Email the team member who holds the ticket, then — separately — send the device owner
    their own copy of the same issue (what it is, who it was given to, when they step in).
    The owner copy has no Acknowledge button (it must not stop the escalation), is sent even
    when the engineer's mail failed, and is never sent twice for the same event on a retry."""
    ok = _send(ticket, domain, r, rec, kind, prefix, headline, kind_note, cc=[], ack=ack)
    if r["cc"] and not any(e["kind"] == f"{kind}_owner" for e in rec["events"]):
        names = ", ".join(u["username"] for u in r["to"])
        device = ticket.get("device_name")
        note = f"You are receiving this copy because you are the owner of {device}."
        if ack:
            note += (f" {names} was asked to acknowledge it; if nobody does within "
                     f"{r['sla_minutes']} minutes you will be asked to step in.")
        _send(ticket, domain, r, rec, f"{kind}_owner", f"[Owner copy] {prefix}",
              owner_headline.format(who=names, device=device, sev=ticket.get("severity"),
                                    domain=DOMAINS.get(domain, domain)),
              note, to=r["cc"], cc=[], ack=False)
    return ok


def _new_rec(ticket, domain, r) -> dict:
    now = datetime.utcnow().isoformat()
    return {
        "ticket_id": ticket["id"], "device_id": ticket.get("device_id"), "device_name": ticket.get("device_name"),
        "severity": ticket.get("severity"), "title": ticket.get("title"), "domain": domain,
        "to": [u["username"] for u in r["to"]], "to_ids": [u["id"] for u in r["to"]],
        "cc": [u["username"] for u in r["cc"]],
        "created_at": now, "cycle_start": now,
        "token": secrets.token_urlsafe(16), "acked_at": None, "acked_by": None, "level": 0,
        "resolved_at": None, "events": [],
    }


def _ensure_rec(ticket, domain):
    """Caller holds _lock. Make sure the ticket has an assignee + routing record -> (rec, r).
    Assignment is independent of email: it happens for every severity and even when SMTP is
    not set up. Whoever already holds the ticket keeps it; a person picked by hand in the
    dashboard is respected; otherwise the ticket takes the next turn in its team's line.
    Returns (None, r) when nobody can take it (no team / owner, or assigned to a free-text name)."""
    _load_routing()
    tid, dev_id, sev = ticket["id"], ticket.get("device_id", ""), ticket.get("severity", "")
    r = resolve(dev_id, domain, sev)
    rec = _routing.get(tid)
    if rec and (rec.get("to_ids") or rec.get("to")):
        return rec, _retarget(r, _assigned(rec, r["to"]))
    name = (ticket.get("assigned_to") or "").strip()
    manual = next((u for u in _users().values() if u["username"] == name), None) if name else None
    if name and not manual:
        return None, r
    if manual:
        r = _retarget(r, [manual])
    else:
        r = resolve(dev_id, domain, sev, advance=True)
        if not r["to"]:
            return None, r
    rec = _routing[tid] = _new_rec(ticket, domain, r)
    if not name:
        store.update_ticket(tid, {"assigned_to": r["to"][0]["username"]})
        ticket["assigned_to"] = r["to"][0]["username"]
    return rec, r


def ensure_assigned(ticket: dict) -> bool:
    """Give an open ticket an assignee (no email). True when it now has one."""
    if not ticket or ticket.get("status") == "resolved":
        return False
    with _lock:
        rec, _r = _ensure_rec(ticket, ticket_domain(ticket))
        if rec is not None:
            _save_routing()
    return rec is not None


def assign_unassigned() -> int:
    """Assign every open ticket that has nobody (oldest first so the line follows the order
    issues were raised). Silent — mail is sent separately. Returns how many were assigned."""
    n = 0
    for t in reversed(store.get_all_tickets()):
        if t["status"] != "resolved" and not (t.get("assigned_to") or "").strip() and ensure_assigned(t):
            n += 1
    return n


# ── event handling ─────────────────────────────────────────────────────────────
def handle_event(event: str, ticket: dict) -> bool:
    """Called from notifier.notify(). Returns True when this module handled the
    email (so the legacy SMTP_TO mail is skipped)."""
    if event in ("diagnosed", "created"):          # test / diagnosis previews use the legacy path
        return False
    domain = ticket_domain(ticket)
    sev, dev_id = ticket.get("severity", ""), ticket.get("device_id", "")
    r = resolve(dev_id, domain, sev)
    if not r["to"]:
        return False
    with _lock:
        _load_routing()
        rec = _routing.get(ticket["id"])
        if event == "ticket_created" or rec is None:
            # A new ticket takes the next turn in the team's line (unless it was already assigned silently).
            rec, r = _ensure_rec(ticket, domain)
            if rec is None:
                return False
            if not any(e["kind"] in ("assigned", "assigned_failed") for e in rec["events"]):
                _send_both(ticket, domain, r, rec, "assigned", "", f"A {ticket.get('severity')} {DOMAINS.get(domain, domain)} issue was assigned to you.",
                           "A {sev} {domain} issue on {device} was assigned to {who}.")
        elif event == "ticket_reopened":
            # Back to whoever already had it — unless they have left the team.
            team_ids = {u["id"] for u in r["team"]}
            keep = [u for u in _assigned(rec, []) if u["id"] in team_ids]
            if keep:
                r = _retarget(r, keep)
            else:
                r = resolve(dev_id, domain, sev, advance=True)
                rec["to"], rec["to_ids"] = [u["username"] for u in r["to"]], [u["id"] for u in r["to"]]
                store.update_ticket(ticket["id"], {"assigned_to": r["to"][0]["username"]})
            rec.update({"acked_at": None, "acked_by": None, "level": 0, "resolved_at": None,
                        "cycle_start": datetime.utcnow().isoformat(), "token": secrets.token_urlsafe(16)})
            _send_both(ticket, domain, r, rec, "reopened", "REOPENED ", "This issue came back after being resolved.",
                       "A {domain} issue on {device} came back and is with {who} again.")
        elif event == "ticket_resolved":
            rec["resolved_at"] = datetime.utcnow().isoformat()
            if load_config()["policy"]["notify_resolution"]:
                r = _retarget(r, _assigned(rec, r["to"]))
                _send_both(ticket, domain, r, rec, "resolved", "RESOLVED ", "This issue has been resolved.",
                           "The {domain} issue on {device} handled by {who} has been resolved.", ack=False)
        else:
            return False
        _save_routing()
    return True


def acknowledge(ticket_id: str, by: str = "dashboard") -> tuple:
    """Mark a ticket as owned by a person. Stops escalation. Returns (ok, message)."""
    with _lock:
        _load_routing()
        rec = _routing.get(ticket_id)
        ticket = store.get_ticket(ticket_id)
        if not ticket:
            return False, "Ticket not found"
        if rec and not rec["acked_at"]:
            rec["acked_at"], rec["acked_by"] = datetime.utcnow().isoformat(), by
            rec["events"].append({"at": rec["acked_at"], "kind": "acknowledged", "to": [], "note": f"by {by}"})
            _save_routing()
        if ticket["status"] == "open":
            store.update_ticket(ticket_id, {"status": "in-progress"})
        return True, "Acknowledged"


def ack_by_token(ticket_id: str, token: str) -> tuple:
    with _lock:
        _load_routing()
        rec = _routing.get(ticket_id)
        if not rec or not secrets.compare_digest(str(rec.get("token", "")), str(token or "")):
            return False, "This acknowledge link is invalid or has expired."
    ok, msg = acknowledge(ticket_id, by="email link")
    return ok, ("Thanks — you're marked as owning this ticket. Escalation has been stopped." if ok else msg)


def run_escalation_cycle():
    """Every minute: if a ticket has not been acknowledged within its SLA, ask the
    owner to act (L1); if still not, tell the escalation contact (L2)."""
    try:
        assign_unassigned()                      # safety net: nobody is ever left without an owner for long
    except Exception as exc:  # pragma: no cover
        print(f"[OWNERSHIP] assign_unassigned failed: {exc}")
    try:
        mail_unsent_assigned()                   # ...and tell the people who were assigned silently
    except Exception as exc:  # pragma: no cover
        print(f"[OWNERSHIP] mail_unsent_assigned failed: {exc}")
    cfg = load_config()
    pol = cfg["policy"]
    now = datetime.utcnow()
    with _lock:
        _load_routing()
        changed = False
        for tid, rec in list(_routing.items()):
            if rec.get("resolved_at") or rec.get("acked_at"):
                continue
            if not any(e["kind"] in ("assigned", "assigned_failed") for e in rec["events"]):
                continue                         # assigned silently, never mailed -> nothing to escalate yet
            ticket = store.get_ticket(tid)
            if not ticket:
                continue
            if ticket["status"] == "resolved":
                rec["resolved_at"] = now.isoformat(); changed = True
                continue
            if ticket["status"] in ("in-progress", "investigating"):    # someone picked it up in the dashboard
                rec["acked_at"], rec["acked_by"] = now.isoformat(), "dashboard"
                rec["events"].append({"at": rec["acked_at"], "kind": "acknowledged", "to": [], "note": "by dashboard"})
                changed = True
                continue
            domain = rec.get("domain") or ticket_domain(ticket)
            r = resolve(ticket.get("device_id", ""), domain, ticket.get("severity", ""))
            age = (now - datetime.fromisoformat(rec["cycle_start"])).total_seconds() / 60
            owner, esc = r["owner"], r["escalation"]
            assigned = _assigned(rec, r["to"])             # the person who actually holds the ticket
            to_ids = {u["id"] for u in assigned}
            if rec["level"] < 1 and age >= r["sla_minutes"] and pol["escalate_to_owner"]:
                rec["level"] = 1; changed = True
                if owner and owner["id"] not in to_ids:
                    _send(ticket, domain, r, rec, "escalated_l1", f"ESCALATION L1 — not acknowledged in {r['sla_minutes']} min ",
                          f"{', '.join(rec['to'])} has not acknowledged this ticket within {r['sla_minutes']} minutes. Please make sure someone takes it.",
                          "You are receiving this because you are the owner of this device.", to=[owner], cc=assigned)
            if rec["level"] < 2 and age >= r["sla2_minutes"]:
                rec["level"] = 2; changed = True
                if esc and esc["id"] not in {u["id"] for u in ([owner] if owner else [])}:
                    _send(ticket, domain, r, rec, "escalated_l2", f"ESCALATION L2 — still not acknowledged after {r['sla2_minutes']} min ",
                          f"Nobody has acknowledged this {ticket.get('severity')} ticket after {r['sla2_minutes']} minutes.",
                          "You are receiving this as the escalation contact for this device.", to=[esc],
                          cc=[u for u in ([owner] if owner else []) + assigned if u["id"] != esc["id"]])
        if changed:
            _save_routing()


# ── owner review: everything on the devices a person owns ─────────────────────
_KIND_LABEL = {
    "assigned": "Assigned to engineer", "assigned_owner": "Owner copy",
    "reopened": "Reopened — engineer", "reopened_owner": "Reopened — owner copy",
    "resolved": "Resolved — engineer", "resolved_owner": "Resolved — owner copy",
    "escalated_l1": "Escalation L1 → owner", "escalated_l2": "Escalation L2", "test": "Test mail",
    "acknowledged": "Acknowledged",
}


def _kind_label(kind: str) -> str:
    failed = kind.endswith("_failed")
    base = kind[:-7] if failed else kind
    is_sms = base.endswith("_sms")
    if is_sms:
        base = base[:-4]
    label = _KIND_LABEL.get(base, base.replace("_", " ").title())
    return ("SMS — " if is_sms else "") + label + (" — FAILED" if failed else "")


def _owned_devices(owner_id: int, cfg: dict = None) -> list:
    """Devices whose owner is this person: their own per-device setting, else the default owner."""
    cfg = cfg or load_config()
    dflt = cfg["default"].get("owner")
    return [d for d in store.get_all_devices()
            if ((cfg["devices"].get(d["id"]) or {}).get("owner") or dflt) == owner_id]


def _mail_state(ticket: dict, rec: dict) -> dict:
    """Was the assignment mail sent? -> {status: sent|failed|not_sent, at, reason}"""
    first = next((e for e in reversed(rec.get("events", [])) if e["kind"] in ("assigned", "assigned_failed")), None)
    if first:
        ok = first["kind"] == "assigned"
        return {"status": "sent" if ok else "failed", "at": first["at"], "reason": "" if ok else first.get("note", "")}
    if not notifier._severity_allowed(ticket.get("severity", "")):
        return {"status": "not_sent", "at": None,
                "reason": f"{ticket.get('severity')} is not in the notify severities (Settings)"}
    assignees = _assigned(rec, [])
    if rec.get("acked_at"):
        return {"status": "not_sent", "at": None,
                "reason": "Acknowledged in the dashboard before any mail was sent — no mail needed"}
    no_mail = [u["username"] for u in assignees if not (u.get("email") or "").strip()]
    if no_mail:
        return {"status": "not_sent", "at": None,
                "reason": f"{', '.join(no_mail)} has no email address saved — add it on the Ownership tab, then press Send mail"}
    if assignees:
        return {"status": "not_sent", "at": None,
                "reason": "Assigned to " + ", ".join(u["username"] for u in assignees) +
                          ", but the assignment mail was never sent (it was assigned after it was raised). "
                          "It goes out automatically within a minute once email is set up, or press Send mail"}
    return {"status": "not_sent", "at": None,
            "reason": "Nobody is assigned yet and no mail was sent — press Send mail (needs someone with this role on the Ownership tab)"}


def owner_review(owner_id: int) -> dict:
    """Everything an owner needs on one page: their devices, every issue found on
    them, the mail that went out (from, to, when) and whether it was picked up."""
    users, cfg = _users(), load_config()
    owner = users.get(owner_id)
    if not owner:
        raise ValueError("That person does not exist")
    devices = _owned_devices(owner_id, cfg)
    ids = {d["id"] for d in devices}
    issues = []
    for t in store.get_all_tickets():
        if t.get("device_id") not in ids:
            continue
        rec = get_routing(t["id"])
        domain = rec.get("domain") or ticket_domain(t)
        sent_to = [{"name": u["username"], "email": u["email"], "role": u["role"]} for u in _assigned(rec, [])]
        events = [{"at": e["at"], "kind": e["kind"], "label": _kind_label(e["kind"]), "ok": not e["kind"].endswith("_failed"),
                   "from": e.get("from", ""), "to": e.get("to", []), "cc": e.get("cc", []),
                   "subject": e.get("subject", ""), "note": e.get("note", "")}
                  for e in rec.get("events", [])]
        resolved = t["status"] == "resolved" or bool(rec.get("resolved_at"))
        if resolved:
            state = "resolved"
        elif rec.get("acked_at") or t["status"] in ("in-progress", "investigating"):
            state = "acknowledged"
        elif rec.get("level", 0) >= 1:
            state = "escalated"
        else:
            state = "awaiting"
        issues.append({
            "ticket_id": t["id"], "device_id": t.get("device_id"), "device_name": t.get("device_name"),
            "title": t.get("title"), "description": t.get("description"), "domain": domain,
            "severity": t.get("severity"), "status": t["status"], "state": state,
            "created_at": t.get("created_at"), "resolved_at": t.get("resolved_at") or rec.get("resolved_at"),
            "occurrences": t.get("occurrences", 1), "reopen_count": t.get("reopen_count", 0),
            "assigned_to": t.get("assigned_to") or (sent_to[0]["name"] if sent_to else ""),
            "assigned_by_hand": bool(t.get("assigned_to")) and not sent_to,
            "sent_to": sent_to, "acked_by": rec.get("acked_by"), "acked_at": rec.get("acked_at"),
            "escalation_level": rec.get("level", 0), "mail": _mail_state(t, rec), "mails": events,
        })
    live = [i for i in issues if i["state"] != "resolved"]
    per_dev = {d["id"]: {"id": d["id"], "name": d["name"], "ip": d.get("ip"), "open": 0, "total": 0} for d in devices}
    for i in issues:
        per_dev[i["device_id"]]["total"] += 1
        per_dev[i["device_id"]]["open"] += i["state"] != "resolved"
    return {
        "owner": {"id": owner["id"], "username": owner["username"], "email": owner["email"], "role": owner["role"]},
        "devices": list(per_dev.values()),
        "summary": {"devices": len(devices), "issues": len(issues), "open": len(live),
                    "awaiting": sum(i["state"] == "awaiting" for i in issues),
                    "escalated": sum(i["state"] == "escalated" for i in issues),
                    "resolved": len(issues) - len(live),
                    "mail_failed": sum(i["mail"]["status"] == "failed" for i in issues),
                    "not_emailed": sum(i["mail"]["status"] == "not_sent" for i in issues)},
        "issues": issues,
    }


def owners_summary() -> list:
    """Everyone who owns at least one device, with a headline count for the picker."""
    users, cfg = _users(), load_config()
    ids = {v.get("owner") for v in cfg["devices"].values()} | {cfg["default"].get("owner")}
    out = []
    for oid in sorted(i for i in ids if i in users):
        devs = _owned_devices(oid, cfg)
        if not devs:
            continue
        dev_ids = {d["id"] for d in devs}
        open_n = sum(1 for t in store.get_all_tickets() if t.get("device_id") in dev_ids and t["status"] != "resolved")
        out.append({"id": oid, "username": users[oid]["username"], "email": users[oid]["email"],
                    "role": users[oid]["role"], "devices": len(devs), "open": open_n})
    return out


def email_owner_review(owner_id: int) -> dict:
    """Mail the owner a snapshot of the open issues on their devices (button on the Ownership tab)."""
    rv = owner_review(owner_id)
    live = [i for i in rv["issues"] if i["state"] != "resolved"]
    o, sm, esc = rv["owner"], rv["summary"], _html.escape
    subject = f"[NetFault Monitor] Device review — {len(live)} open issue(s) on your {sm['devices']} device(s)"
    lines = [f"Hello {o['username']},", "",
             f"Devices you own: {sm['devices']}    Open issues: {sm['open']}    Awaiting acknowledge: {sm['awaiting']}    "
             f"Escalated: {sm['escalated']}    Resolved: {sm['resolved']}", ""]
    rows = ""
    for i in live:
        who = ", ".join(f"{p['name']} <{p['email']}>" for p in i["sent_to"]) or "nobody (see Ownership)"
        m = i["mail"]
        mail = {"sent": f"emailed {m['at']} UTC", "failed": f"EMAIL FAILED: {m['reason']}", "not_sent": f"not emailed: {m['reason']}"}[m["status"]]
        lines += [f"[{i['severity']}] {i['device_name']} — {i['title']}  ({i['ticket_id']})",
                  f"    Domain: {i['domain']}   Status: {i['state']}", f"    Sent to: {who}", f"    Mail: {mail}", ""]
        rows += (f"<tr><td style='padding:6px 10px;border-bottom:1px solid #eee'><b>{esc(i['severity'] or '')}</b></td>"
                 f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{esc(i['device_name'] or '')}<br><span style='color:#5f6368'>{esc(i['title'] or '')} ({esc(i['ticket_id'])})</span></td>"
                 f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{esc(i['domain'])}</td>"
                 f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{esc(who)}</td>"
                 f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{esc(i['state'])}<br><span style='color:#5f6368'>{esc(mail)}</span></td></tr>")
    if not live:
        lines.append("No open issues on your devices.")
    lines += ["", f"Full review: {_public_url()}  (Ownership tab)", "", "— NetFault Monitor"]
    html = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#202124;max-width:760px'>"
            f"<p>Hello {esc(o['username'])},</p><p><b>{sm['open']}</b> open issue(s) on your <b>{sm['devices']}</b> device(s) — "
            f"{sm['awaiting']} awaiting acknowledge, {sm['escalated']} escalated, {sm['resolved']} resolved.</p>"
            + (f"<table style='border-collapse:collapse;width:100%'><tr style='text-align:left;color:#5f6368'><th style='padding:6px 10px'>Sev</th><th style='padding:6px 10px'>Device / issue</th><th style='padding:6px 10px'>Domain</th><th style='padding:6px 10px'>Sent to</th><th style='padding:6px 10px'>Status</th></tr>{rows}</table>" if live else "<p>No open issues on your devices.</p>")
            + f"<p><a href='{esc(_public_url())}'>Open the dashboard</a></p></div>")
    ok, err = notifier.send_mail([o["email"]], [], subject, "\n".join(lines), html)
    if not ok:
        raise RuntimeError(err)
    return {"to": o["email"], "open": len(live)}


def route_ticket(ticket_id: str) -> dict:
    """Assign + email a ticket that was never mailed (raised before ownership was set up)
    or whose mail failed. A failed one is re-sent to the SAME person; a never-mailed one
    goes to the person already assigned in the dashboard, else the next in the team's line.
    Sent mail is never sent twice. Returns {"status": sent|failed|already_sent, "to": [...]}."""
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        raise ValueError("Ticket not found")
    if ticket["status"] == "resolved":
        raise ValueError("This ticket is already resolved")
    domain, sev, dev_id = ticket_domain(ticket), ticket.get("severity", ""), ticket.get("device_id", "")
    with _lock:
        _load_routing()
        rec0 = _routing.get(ticket_id)
        if rec0 and any(e["kind"] == "assigned" for e in rec0["events"]):
            return {"status": "already_sent", "to": rec0.get("to", [])}
        first_time = not (rec0 and any(e["kind"] in ("assigned", "assigned_failed") for e in rec0["events"]))
        rec, r = _ensure_rec(ticket, domain)           # existing assignee (retry), hand-picked person, or next in line
        if rec is not None and first_time:
            # Nobody has been told yet, so the acknowledge clock starts now -- not back when the ticket was raised
            # (otherwise an old ticket would escalate to the owner the second its first mail went out).
            rec["cycle_start"], rec["level"] = datetime.utcnow().isoformat(), 0
        if rec is None or not r["to"]:
            raise ValueError("Nobody is set up for this device / domain yet (add a person with this role or an owner), "
                             "or it is assigned to someone who is not a listed user")
        ok = _send_both(ticket, domain, r, rec, "assigned", "", f"A {ticket.get('severity')} {DOMAINS.get(domain, domain)} issue was assigned to you.",
                        "A {sev} {domain} issue on {device} was assigned to {who}.")
        _save_routing()
        note = "" if ok else (next((e.get("note") for e in reversed(rec["events"]) if e["kind"] == "assigned_failed"), "") or "Email failed")
    return {"status": "sent" if ok else "failed", "to": [u["email"] for u in r["to"]], "error": note}


AUTO_MAIL_BATCH = 3    # per cycle (1 min): a backlog -- or a mail outage -- is never hammered


def mail_unsent_assigned(limit: int = AUTO_MAIL_BATCH) -> int:
    """Tickets that were assigned silently (the back-fill, or raised before routing / SMTP was set up)
    were never told to anybody, and escalation ignores them -- they would sit there forever until
    someone pressed Send mail. Mail the person who holds them now, oldest first, a few per cycle.
    Skipped: resolved / picked-up / acknowledged tickets, severities below the notify setting,
    people with no email, and anything already attempted (a failed mail is Retry, not auto-repeat).
    Turn off with AUTO_MAIL_UNSENT=0. Returns how many mails went out."""
    if os.getenv("AUTO_MAIL_UNSENT", "1").strip().lower() in ("0", "false", "no", "off"):
        return 0
    if not notifier.smtp_settings()["host"]:
        return 0
    done = 0
    for t in reversed(store.get_all_tickets()):
        if done >= limit:
            break
        if t["status"] in ("resolved", "in-progress", "investigating"):
            continue
        if not notifier._severity_allowed(t.get("severity", "")):
            continue
        with _lock:
            _load_routing()
            rec = _routing.get(t["id"])
            if (not rec or rec.get("acked_at") or rec.get("resolved_at")
                    or any(e["kind"] in ("assigned", "assigned_failed") for e in rec["events"])):
                continue
            people = _assigned(rec, [])
            if not people or any(not (u.get("email") or "").strip() for u in people):
                continue
        try:
            route_ticket(t["id"])
            done += 1
        except Exception as exc:  # pragma: no cover
            print(f"[OWNERSHIP] auto-mail {t['id']} failed: {exc}")
    return done


def route_pending(owner_id: int) -> dict:
    """Send every open, not-yet-mailed (or failed) issue on this owner's devices."""
    out = {"sent": 0, "failed": 0, "skipped": 0, "errors": []}
    for i in owner_review(owner_id)["issues"]:
        if i["state"] == "resolved" or i["mail"]["status"] == "sent":
            continue
        try:
            res = route_ticket(i["ticket_id"])
        except ValueError as e:
            out["skipped"] += 1; out["errors"].append(f"{i['ticket_id']}: {e}"); continue
        out["sent" if res["status"] == "sent" else "failed"] += 1
        if res["status"] == "failed" and res["error"] not in out["errors"]:
            out["errors"].append(res["error"])
    return out


def send_test(device_id: str, domain: str, severity: str) -> dict:
    """Send a clearly-marked test mail to whoever would receive this kind of issue."""
    r = resolve(device_id, domain, severity)
    if not r["to"]:
        raise ValueError("Nobody is configured for this device / domain yet")
    dev = store.get_device(device_id) or {}
    ticket = {"id": "TKT-TEST", "device_name": dev.get("name", "?"), "severity": severity, "status": "open",
              "title": f"TEST — {DOMAINS.get(domain, domain)} routing check",
              "description": "This is a test message from the Ownership page. No real issue exists.",
              "created_at": datetime.utcnow().isoformat()}
    rec = {"events": [], "token": ""}
    ok = _send(ticket, domain, r, rec, "test", "TEST ", "Routing test — you would receive this kind of issue for this device.", ack=False)
    if not ok:
        raise RuntimeError(rec["events"][-1]["note"] or "Email failed")
    return {"to": [u["email"] for u in r["to"]], "cc": [u["email"] for u in r["cc"]]}
