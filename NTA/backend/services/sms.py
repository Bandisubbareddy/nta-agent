"""SMS alerts -- optional, per person.

A person (Settings -> Users / Ownership -> Add person) can have a mobile number. When they do,
every alert mail that goes to them is also sent to their phone. No number = email only.

Pick a provider in backend/.env (nothing is sent until one is configured):

  SMS_PROVIDER=twilio
  TWILIO_ACCOUNT_SID=ACxxxxxxxx
  TWILIO_AUTH_TOKEN=xxxxxxxx
  TWILIO_FROM=+15551234567              # or TWILIO_MESSAGING_SERVICE_SID=MGxxxx

  SMS_PROVIDER=webhook                   # any other SMS gateway (MSG91, Fast2SMS, your own bridge ...)
  SMS_WEBHOOK_URL=https://...            # receives POST {"to": "+9198...", "message": "..."} as JSON
  SMS_WEBHOOK_AUTH=Bearer xxxx           # optional, sent as the Authorization header

  SMS_PROVIDER=fast2sms                  # India -- https://www.fast2sms.com  (Dev API -> API Key)
  FAST2SMS_API_KEY=xxxxxxxx
  FAST2SMS_ROUTE=q                       # q = Quick SMS (no DLT template, needs wallet balance)
                                         # dlt = approved DLT template: also set FAST2SMS_SENDER_ID,
                                         #       FAST2SMS_MESSAGE_ID (template id) and optionally FAST2SMS_VARIABLES
                                         #       (comma list of placeholders, e.g. severity,device,title,id,headline)

  SMS_DEFAULT_COUNTRY_CODE=+91           # lets people type 98765 43210 without the country code

Wording (India needs every SMS to match a template approved on a DLT portal, so you can set it):
  SMS_TEMPLATE=[NetFault Monitor] {severity} alert on {device}: {title} ({id}). {headline}
      placeholders: {severity} {device} {title} {id} {domain} {headline} {link}
  The Acknowledge link is only added when PUBLIC_URL is set (a localhost link is useless on a phone, and
  unregistered links are blocked by DLT). Put {link} in SMS_TEMPLATE to place it yourself, or SMS_INCLUDE_LINK=0 to never add it.
  The webhook also receives the same values as separate fields, so a bridge can fill a DLT template's variables:
      {"to": "+91...", "message": "<final text>", "fields": {"severity": "P2", "device": "...", ...}}
"""
import logging
import os
import re

import requests

log = logging.getLogger(__name__)
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
MAX_LEN = 480          # characters per alert (a few SMS segments)


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def normalize_phone(raw) -> str:
    """'' for no number; otherwise E.164 (+919876543210). Raises ValueError for anything unusable."""
    s = re.sub(r"[\s\-().]", "", str(raw or ""))
    if not s:
        return ""
    if s.startswith("00"):
        s = "+" + s[2:]
    if not s.startswith("+"):
        cc = _env("SMS_DEFAULT_COUNTRY_CODE")
        if not cc:
            raise ValueError("Enter the mobile number with its country code, e.g. +91 98765 43210")
        s = (cc if cc.startswith("+") else "+" + cc) + s.lstrip("0")
    if not _E164.match(s):
        raise ValueError("That does not look like a mobile number — use the country code, e.g. +91 98765 43210")
    return s


DEFAULT_TEMPLATE = "[NetFault Monitor] {severity} {title} ({id}) - {headline}"


class _Blank(dict):
    def __missing__(self, key):          # an unknown {placeholder} in SMS_TEMPLATE renders as nothing
        return ""


def build_text(fields: dict) -> str:
    """The SMS wording: SMS_TEMPLATE (or the default) filled from the alert's fields, plus the acknowledge link
    when there is one and the template does not already place {link} itself."""
    tpl = _env("SMS_TEMPLATE") or DEFAULT_TEMPLATE
    try:
        text = tpl.format_map(_Blank({k: ("" if v is None else v) for k, v in fields.items()}))
    except (ValueError, IndexError):     # a malformed template must never stop an alert
        text = DEFAULT_TEMPLATE.format_map(_Blank(fields))
    link = fields.get("link") or ""
    if link and "{link}" not in tpl and _env("SMS_INCLUDE_LINK").lower() not in ("0", "false", "no", "off"):
        text += f" Acknowledge: {link}"
    return " ".join(text.split())[:MAX_LEN]


def provider() -> str:
    return _env("SMS_PROVIDER").lower()


def configured() -> bool:
    p = provider()
    if p == "twilio":
        return bool(_env("TWILIO_ACCOUNT_SID") and _env("TWILIO_AUTH_TOKEN")
                    and (_env("TWILIO_FROM") or _env("TWILIO_MESSAGING_SERVICE_SID")))
    if p == "webhook":
        return bool(_env("SMS_WEBHOOK_URL"))
    if p == "fast2sms":
        if not _env("FAST2SMS_API_KEY"):
            return False
        if (_env("FAST2SMS_ROUTE") or "q").lower() == "dlt":
            return bool(_env("FAST2SMS_SENDER_ID") and _env("FAST2SMS_MESSAGE_ID"))
        return True
    return False


def _send_one(number: str, text: str, fields: dict = None) -> None:
    """Send one SMS; raises RuntimeError with a readable reason on failure."""
    p = provider()
    if p == "twilio":
        sid = _env("TWILIO_ACCOUNT_SID")
        data = {"To": number, "Body": text}
        if _env("TWILIO_MESSAGING_SERVICE_SID"):
            data["MessagingServiceSid"] = _env("TWILIO_MESSAGING_SERVICE_SID")
        else:
            data["From"] = _env("TWILIO_FROM")
        resp = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                             data=data, auth=(sid, _env("TWILIO_AUTH_TOKEN")), timeout=15)
        if resp.status_code >= 300:
            try:
                msg = resp.json().get("message") or resp.text
            except ValueError:
                msg = resp.text
            raise RuntimeError(f"Twilio {resp.status_code}: {msg}"[:300])
    elif p == "webhook":
        headers = {"Content-Type": "application/json"}
        if _env("SMS_WEBHOOK_AUTH"):
            headers["Authorization"] = _env("SMS_WEBHOOK_AUTH")
        payload = {"to": number, "message": text}
        if fields:
            payload["fields"] = fields
        resp = requests.post(_env("SMS_WEBHOOK_URL"), json=payload, headers=headers, timeout=15)
        if resp.status_code >= 300:
            raise RuntimeError(f"SMS gateway answered {resp.status_code}: {resp.text[:200]}")
    elif p == "fast2sms":
        # Fast2SMS wants the 10-digit Indian number without +91
        digits = re.sub(r"\D", "", number)
        if digits.startswith("91") and len(digits) == 12:
            digits = digits[2:]
        route = (_env("FAST2SMS_ROUTE") or "q").lower()
        headers = {"authorization": _env("FAST2SMS_API_KEY"), "Content-Type": "application/json"}
        payload = {"route": route, "numbers": digits, "flash": 0}
        if route == "dlt":
            payload["sender_id"] = _env("FAST2SMS_SENDER_ID")
            payload["message"] = _env("FAST2SMS_MESSAGE_ID")
            names = [n.strip() for n in _env("FAST2SMS_VARIABLES").split(",") if n.strip()]
            if names and fields:
                payload["variables_values"] = "|".join(str(fields.get(n, "")) for n in names)
        else:
            payload["message"] = text
            payload["language"] = "english"
        resp = requests.post("https://www.fast2sms.com/dev/bulkV2", json=payload, headers=headers, timeout=15)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code >= 300 or not body.get("return"):
            reason = body.get("message") or resp.text[:200]
            if isinstance(reason, list):
                reason = "; ".join(map(str, reason))
            raise RuntimeError(f"Fast2SMS {body.get('status_code', resp.status_code)}: {reason}"[:300])
    else:
        raise RuntimeError("SMS is not set up (set SMS_PROVIDER in backend/.env and restart the backend)")


def send_sms(numbers, text: str, fields: dict = None):
    """Text every number. Returns (sent: [numbers], failed: [(number, reason)]). Never raises.
    `fields` (optional) are the alert's separate values, passed on to the webhook provider."""
    text = " ".join(str(text).split())[:MAX_LEN]
    sent, failed = [], []
    for n in dict.fromkeys(numbers):               # no duplicates, keep order
        try:
            _send_one(n, text, fields)
            sent.append(n)
        except Exception as exc:                   # noqa: BLE001 -- one bad number must not stop the rest
            failed.append((n, str(exc) or exc.__class__.__name__))
            log.warning("SMS to %s failed: %s", n, exc)
    return sent, failed
