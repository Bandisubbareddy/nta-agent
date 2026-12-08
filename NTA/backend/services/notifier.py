"""
Sends the "Email/Teams Alert" step of the pipeline once a ticket is
created. Both are best-effort: a notification failure never blocks
ticket creation.
"""
import os
import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import requests

log = logging.getLogger("nta.notifier")


# ─────────────────────────────────────────────────────────────────────────────
# Dict-based API — used by the store.py/correlation.py pipeline (trap_listener,
# poller, health, pipeline.py, routes/notifications.py). Reads directly from
# os.environ (this side of the app has no Flask app_config to thread through
# background threads), using the variable names already in backend/.env:
#   SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, SMTP_TO,
#   TEAMS_WEBHOOK_URL, NOTIFY_SEVERITIES
# ─────────────────────────────────────────────────────────────────────────────

def _env(*names, default=""):
    """First non-empty environment variable among `names`. The shipped .env uses
    SMTP_USERNAME / SMTP_PASSWORD / ALERT_EMAIL_FROM / ALERT_EMAIL_TO while older
    code read SMTP_USER / SMTP_PASS / SMTP_FROM / SMTP_TO — accept both so mail
    works whichever names are in backend/.env."""
    for n in names:
        v = os.getenv(n)
        if v and v.strip():
            return v.strip()
    return default


def _clean_password(host: str, password: str) -> str:
    """Google shows App Passwords as 'abcd efgh ijkl mnop' (with spaces). Gmail wants them
    without the spaces, and pasting them as shown is the most common cause of 535 errors."""
    if "gmail" in (host or "").lower() or "google" in (host or "").lower():
        return "".join(password.split())
    return password


def explain_smtp_error(exc: Exception) -> str:
    """Turn a raw smtplib error into something the person can act on."""
    code = getattr(exc, "smtp_code", None)
    text = str(exc)
    if code == 535 or "BadCredentials" in text or "Username and Password not accepted" in text:
        return ("The mail server rejected the login. For Gmail, SMTP_PASSWORD must be a 16-character "
                "Google App Password (Google Account > Security > 2-Step Verification > App passwords), "
                "not the normal account password, and SMTP_USERNAME must be that same account.")
    if code == 530 or "Authentication Required" in text:
        return ("The server requires a login first. SMTP_USERNAME / SMTP_PASSWORD are empty, or the "
                "earlier login was refused. Fix the credentials in backend/.env and restart the backend.")
    if isinstance(exc, smtplib.SMTPServerDisconnected) or "unexpectedly closed" in text:
        return ("The mail server closed the connection. Check SMTP_HOST / SMTP_PORT (587 = STARTTLS, "
                "465 = SSL), that this machine may connect out on that port, and wait a few minutes "
                "in case Gmail temporarily blocked the account after repeated failed logins.")
    if isinstance(exc, (TimeoutError, OSError)):
        return "Could not reach the mail server. Check SMTP_HOST / SMTP_PORT and the network/firewall."
    return ""


def smtp_settings() -> dict:
    user = _env("SMTP_USER", "SMTP_USERNAME")
    return {
        "host": _env("SMTP_HOST"),
        "port": int(_env("SMTP_PORT", default="587") or 587),
        "user": user,
        "password": _clean_password(_env("SMTP_HOST"), _env("SMTP_PASS", "SMTP_PASSWORD")),
        "sender": _env("SMTP_FROM", "ALERT_EMAIL_FROM", default=user),
        "to": _env("SMTP_TO", "ALERT_EMAIL_TO"),
    }


def sender_address() -> str:
    """The From: address every alert mail is sent with."""
    return smtp_settings()["sender"]


def _smtp_send(cfg: dict, sender: str, recipients: list, raw: str):
    """One SMTP conversation: SSL on 465, STARTTLS otherwise, login when a user is set."""
    cls = smtplib.SMTP_SSL if cfg["port"] == 465 else smtplib.SMTP
    with cls(cfg["host"], cfg["port"], timeout=10) as server:
        if cfg["port"] != 465:
            server.starttls()
        if cfg["user"]:
            server.login(cfg["user"], cfg["password"])
        server.sendmail(sender, recipients, raw)


def configured_channels() -> list:
    """Which notification channels are actually configured right now."""
    channels = []
    cfg = smtp_settings()
    routed = False
    try:                                   # people picked on the Ownership tab count as "configured"
        from services import ownership
        routed = ownership.is_configured()
    except Exception:
        pass
    if cfg["host"] and (cfg["to"] or routed):
        channels.append("email")
    if _teams_url():
        channels.append("teams")
    return channels


def _teams_url() -> str:
    url = os.getenv("TEAMS_WEBHOOK_URL", "").strip()
    return "" if (not url or "your-webhook-url" in url) else url      # ignore the .env.example placeholder


def _severity_allowed(severity: str) -> bool:
    allowed = os.getenv("NOTIFY_SEVERITIES", "P1,P2")
    allowed = {s.strip().upper() for s in allowed.split(",") if s.strip()}
    return (severity or "").upper() in allowed


def _email_dict(event: str, ticket: dict) -> bool:
    cfg = smtp_settings()
    host, to = cfg["host"], cfg["to"]
    if not host or not to:
        return False
    verb = "opened" if event == "ticket_created" else event.replace("_", " ")
    subject = f"[NetFault Monitor] {ticket.get('severity', '')} ticket {ticket.get('id', '')} {verb} — {ticket.get('device_name', '')}"
    body = (
        f"Ticket {ticket.get('id')} {verb}\n"
        f"Device: {ticket.get('device_name')}\n"
        f"Severity: {ticket.get('severity')}\n"
        f"Status: {ticket.get('status')}\n"
        f"Description: {ticket.get('description', '')}\n"
    )
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = cfg["sender"]
    msg["To"] = to
    try:
        _smtp_send(cfg, msg["From"], [addr.strip() for addr in to.split(",")], msg.as_string())
        log.info("Email alert sent for ticket %s", ticket.get("id"))
        return True
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Email alert failed for ticket %s: %s", ticket.get("id"), exc)
        return False


def _teams_dict(event: str, ticket: dict) -> bool:
    url = _teams_url()
    if not url:
        return False
    card = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": "D93025" if ticket.get("severity") == "P1" else "F2C744",
        "summary": f"NetFault Monitor ticket {ticket.get('id')} for {ticket.get('device_name')}",
        "title": f"🚨 Ticket {ticket.get('id')} — {ticket.get('device_name')}",
        "text": (
            f"**Event:** {event}  \n"
            f"**Severity:** {ticket.get('severity')}  \n"
            f"**Description:** {ticket.get('description', '')}"
        ),
    }
    try:
        resp = requests.post(url, json=card, timeout=10)
        resp.raise_for_status()
        log.info("Teams alert sent for ticket %s", ticket.get("id"))
        return True
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Teams alert failed for ticket %s: %s", ticket.get("id"), exc)
        return False


def send_mail(to: list, cc: list, subject: str, text: str, html: str = "") -> tuple:
    """Generic SMTP send used by the ownership / escalation flow.
    Returns (ok, error_message). Never raises."""
    cfg = smtp_settings()
    if not cfg["host"]:
        return False, "SMTP is not configured — set SMTP_HOST / SMTP_USER / SMTP_PASS in backend/.env"
    clean = lambda v: " ".join(str(v or "").split())            # no newlines in headers
    sender = cfg["sender"]
    if html:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(text, "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))
    else:
        msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = clean(subject), sender, ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    try:
        _smtp_send(cfg, sender, list(dict.fromkeys(to + cc)), msg.as_string())
        return True, ""
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Mail to %s failed: %s", to, exc)
        hint = explain_smtp_error(exc)
        return False, f"Could not send email: {hint} (server said: {exc})" if hint else f"Could not send email: {exc}"


def notify(event: str, ticket: dict):
    """Single entry point the v2 (store.py) pipeline calls: 'Email/Teams
    Alert' step of the diagram. Best-effort on both channels; a failure on
    one never blocks the other or the ticket that already exists."""
    # Every ticket gets an assignee, even ones too low-severity to be emailed.
    if event == "ticket_created":
        try:
            from services import ownership
            ownership.ensure_assigned(ticket)
        except Exception as exc:  # pragma: no cover
            log.warning("Auto-assign failed for %s: %s", ticket.get("id"), exc)
    if not _severity_allowed(ticket.get("severity", "")):
        log.info("Ticket %s severity %s below NOTIFY_SEVERITIES, skipping.",
                  ticket.get("id"), ticket.get("severity"))
        return
    # Per-device owner / domain routing (Ownership tab). If nobody is
    # configured for this device, fall back to the old single SMTP_TO list.
    routed = False
    try:
        from services import ownership
        routed = ownership.handle_event(event, ticket)
    except Exception as exc:  # pragma: no cover
        log.warning("Ownership routing failed for %s: %s", ticket.get("id"), exc)
    if not routed:
        _email_dict(event, ticket)
    _teams_dict(event, ticket)


def send_email_alert(app_config, ticket, device, alert):
    if not app_config["SMTP_HOST"] or not app_config["ALERT_EMAIL_TO"]:
        log.info("Email alerting not configured, skipping.")
        return False
    subject = f"[NTA] {ticket.severity.upper()} ticket #{ticket.id} — {device.name}"
    body = (
        f"Ticket #{ticket.id} opened for {device.name} ({device.ip})\n"
        f"Interface: {alert.interface}\n"
        f"Type: {alert.alert_type}\n"
        f"Message: {alert.message}\n"
        f"Status: {ticket.status}\n"
    )
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = app_config["ALERT_EMAIL_FROM"]
    msg["To"] = app_config["ALERT_EMAIL_TO"]

    try:
        with smtplib.SMTP(app_config["SMTP_HOST"], app_config["SMTP_PORT"], timeout=10) as server:
            server.starttls()
            if app_config["SMTP_USERNAME"]:
                server.login(app_config["SMTP_USERNAME"], app_config["SMTP_PASSWORD"])
            server.sendmail(app_config["ALERT_EMAIL_FROM"], [app_config["ALERT_EMAIL_TO"]], msg.as_string())
        log.info("Email alert sent for ticket #%s", ticket.id)
        return True
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Email alert failed for ticket #%s: %s", ticket.id, exc)
        return False


def send_teams_alert(app_config, ticket, device, alert):
    if not app_config["TEAMS_WEBHOOK_URL"]:
        log.info("Teams alerting not configured, skipping.")
        return False
    card = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": "D93025" if ticket.severity == "critical" else "F2C744",
        "summary": f"New NTA ticket for {device.name}",
        "title": f"🚨 Ticket #{ticket.id} — {device.name}",
        "text": (
            f"**Interface:** {alert.interface}  \n"
            f"**Type:** {alert.alert_type}  \n"
            f"**Message:** {alert.message}  \n"
            f"**Severity:** {ticket.severity}"
        ),
    }
    try:
        resp = requests.post(app_config["TEAMS_WEBHOOK_URL"], json=card, timeout=10)
        resp.raise_for_status()
        log.info("Teams alert sent for ticket #%s", ticket.id)
        return True
    except Exception as exc:  # pragma: no cover - infra dependent
        log.warning("Teams alert failed for ticket #%s: %s", ticket.id, exc)
        return False
