"""
Physical-layer monitoring: optical power (transceiver DOM), transceiver
temperature, link flapping and OTDR fibre-test results.

Every fault raised here goes through correlation.raise_alert(), so it is
de-duplicated, grouped into an incident and turned into a ticket exactly like
any other alert (and auto-resolves when the reading returns to normal).

  * DOM polling (SSH):  Rx/Tx power + temperature per optic, every
    OPTICAL_POLL_INTERVAL seconds.  Low light / no light / failing laser /
    hot optic / sudden power drop  ->  ticket.
  * Link flapping:      repeated up/down transitions in a short window
    (typical of a damaged connector or a marginal fibre)  ->  ticket.
  * OTDR results:       ingested through POST /api/optical/otdr (webhook from
    your OTDR system, a script, or the manual form in the UI).  A break, a
    high-loss event or a loss increase against the reference trace  ->  ticket
    that says *how many km from the A-end* the fault is.

Thresholds can be changed with environment variables (see below).

What is NOT an optical fault (and therefore never becomes a ticket)
  * Devices flagged ``no_optics: true`` / ``simulated: true`` in devices.yaml (virtual or
    lab platforms such as cEOS, vMX, XRv, SR Linux have no real transceivers; their
    "-Inf dBm" readings are placeholders, not a cut fibre).
  * A port that has NEVER carried light since monitoring began (empty cage, unused or
    virtual port).  It is shown as "Not in use".  The moment it has carried light once, a
    later loss of light is a real fault.  This memory survives restarts
    (instance/optical_seen.json).
  * An administratively-down port (somebody shut it on purpose).
  * Impossible values (Rx/Tx above +15 dBm, temperature outside -40..125 °C) are
    discarded as sensor garbage instead of being turned into alarms.
"""
import json
import os
import re
import statistics
import threading
import time
import uuid
from collections import deque
from datetime import datetime

import store
from services import correlation, alert_policy
from services.ssh import run_command

# ── Thresholds (dBm / °C / dB) ─────────────────────────────────────────────────
RX_WARN    = float(os.getenv("OPTICAL_RX_WARN_DBM", "-18"))    # low light
RX_CRIT    = float(os.getenv("OPTICAL_RX_CRIT_DBM", "-24"))    # about to fail
RX_LOS     = float(os.getenv("OPTICAL_RX_LOS_DBM",  "-30"))    # effectively no light
TX_LOW     = float(os.getenv("OPTICAL_TX_LOW_DBM",  "-9"))     # laser weak / failing
RX_HIGH    = float(os.getenv("OPTICAL_RX_HIGH_DBM", "1.0"))    # too much light (overload) — raise it for long-reach (ER/ZR) optics
TX_OFF     = float(os.getenv("OPTICAL_TX_OFF_DBM",  "-30"))    # our own laser is off / dead
MISSING_CYCLES = int(os.getenv("OPTICAL_MISSING_CYCLES", "3")) # polls in a row an optic may be absent before "not reporting"
TEMP_WARN  = float(os.getenv("OPTICAL_TEMP_WARN_C", "70"))
TEMP_CRIT  = float(os.getenv("OPTICAL_TEMP_CRIT_C", "80"))
DROP_DB    = float(os.getenv("OPTICAL_DROP_DB", "3"))          # sudden Rx drop vs. recent baseline
FLAP_COUNT  = int(os.getenv("LINK_FLAP_COUNT", "3"))
FLAP_WINDOW = int(os.getenv("LINK_FLAP_WINDOW_SECONDS", "600"))
OTDR_EVENT_WARN_DB  = float(os.getenv("OTDR_EVENT_WARN_DB", "1.0"))    # one splice/connector losing this much
OTDR_EVENT_CRIT_DB  = float(os.getenv("OTDR_EVENT_CRIT_DB", "3.0"))
OTDR_REFLECT_DB     = float(os.getenv("OTDR_REFLECTANCE_DB", "-35"))   # worse (higher) than this = bad connector
OTDR_LOSS_INC_WARN  = float(os.getenv("OTDR_LOSS_INCREASE_WARN_DB", "1.0"))
OTDR_LOSS_INC_CRIT  = float(os.getenv("OTDR_LOSS_INCREASE_CRIT_DB", "3.0"))
POLL_SECONDS = int(os.getenv("OPTICAL_POLL_INTERVAL", "60"))
NO_LIGHT_DBM = -40.0   # what "-Inf dBm" / "N/A" no-light readings are stored as

THRESHOLDS = {
    "rx_warn_dbm": RX_WARN, "rx_crit_dbm": RX_CRIT, "rx_los_dbm": RX_LOS, "tx_low_dbm": TX_LOW,
    "rx_high_dbm": RX_HIGH, "tx_off_dbm": TX_OFF, "missing_cycles": MISSING_CYCLES,
    "temp_warn_c": TEMP_WARN, "temp_crit_c": TEMP_CRIT, "drop_db": DROP_DB,
    "flap_count": FLAP_COUNT, "flap_window_s": FLAP_WINDOW,
    "otdr_event_warn_db": OTDR_EVENT_WARN_DB, "otdr_event_crit_db": OTDR_EVENT_CRIT_DB,
    "otdr_loss_increase_warn_db": OTDR_LOSS_INC_WARN,
}

_lock = threading.RLock()
_readings: dict = {}        # "device_id|iface" -> reading dict
_report: dict = {}          # device name -> {"count": n, "note": str}
_flaps: dict = {}           # "device_id|iface" -> deque[timestamps]
_polled: dict = {}          # device_id -> ports asked about on the last IOS-XR poll
_missing: dict = {}         # "device_id|iface" -> polls in a row where the optic was absent

# every alert type this module can own for an interface (used for auto-resolve)
_DOM_TYPES = ("Optical Signal Lost (LOS)", "Optical Rx Power Critical", "Optical Rx Power Low",
              "Optical Tx Power Low", "Transceiver Temperature High", "Optical Power Degrading",
              "Optical Rx Power High", "Optical Tx Laser Off", "Transceiver Not Reporting")
_OTDR_TYPES = ("Fibre Cut (OTDR)", "Fibre Fault (OTDR)", "Fibre Degradation (OTDR)")


# ── "has this port ever carried light?" memory ───────────────────────────────────
_SEEN_PATH = os.getenv("OPTICAL_SEEN_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "instance", "optical_seen.json")
_seen_lock = threading.Lock()
_seen = None                       # set[str] of "device_id|iface" that have carried light


def _seen_set():
    global _seen
    if _seen is None:
        try:
            with open(_SEEN_PATH, encoding="utf-8") as f:
                _seen = set(json.load(f))
        except (OSError, ValueError, TypeError):
            _seen = set()
    return _seen


def _was_lit(key):
    with _seen_lock:
        return key in _seen_set()


def _mark_lit(key):
    with _seen_lock:
        seen = _seen_set()
        if key in seen:
            return
        seen.add(key)
        try:                       # atomic write: a crash must never leave a half-written file
            os.makedirs(os.path.dirname(_SEEN_PATH), exist_ok=True)
            tmp = _SEEN_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(sorted(seen), f)
            os.replace(tmp, _SEEN_PATH)
        except OSError as e:
            print(f"[OPTICAL] could not save optical_seen.json: {e}")


def _clean_power(v):
    """dBm reading -> usable value.  Garbage above +15 dBm is dropped; anything below the
    no-light sentinel is stored as the sentinel."""
    if v is None:
        return None
    if v > 15:
        return None
    return max(v, NO_LIGHT_DBM)


def _clean_temp(v):
    return v if v is not None and -40 <= v <= 125 else None


def optics_disabled(device):
    """True for virtual / lab devices that have no real transceivers."""
    return bool(device.get("no_optics")) or alert_policy.is_simulated(device)


def _forget_device(device):
    """Remove readings and resolve open optical alarms of a device that has no optics."""
    with _lock:
        for k in [k for k, r in _readings.items()
                  if r.get("device_id") == device["id"] and not r.get("simulated")]:
            _readings.pop(k, None)
    for a in list(store.get_all_alerts()):
        if a["device_id"] == device["id"] and a["status"] != "resolved" and (
                a.get("type") in _DOM_TYPES or a.get("type") in _OTDR_TYPES):
            store.resolve_alert(a["id"])
            _emit("alert:resolved", {"id": a["id"]})


def _emit(event, data):
    if event == "alert:new" and (not data or data.get("suppressed")):
        return            # dropped by the alert policy: nothing was raised
    try:
        from services.poller import _emit as emit   # lazy: poller imports this module
        emit(event, data)
    except Exception:
        pass


def _key(device_id, iface):
    return f"{device_id}|{iface}"


# ══════════════════════════════════════════════════════════════════════════════
#  DOM parsing  (best-effort per vendor — /api/optical/<id>/raw shows raw output)
# ══════════════════════════════════════════════════════════════════════════════
def _os_key(device):
    dt = (device.get("device_type") or "").lower()
    if "junos" in dt or "juniper" in dt: return "junos"
    if "nxos" in dt: return "nxos"
    if "arista" in dt or "eos" in dt: return "eos"
    if "nokia" in dt or "srl" in dt: return "srl"
    if "xr" in dt: return "xr"
    return "ios"


def _f(tok):
    """'-2.31' -> -2.31 ; '- Inf' / 'Inf' / 'N/A' -> None ; '-Inf' -> NO_LIGHT_DBM"""
    t = (tok or "").strip().lower().replace(" ", "")
    if t in ("-inf", "-infinity"):
        return NO_LIGHT_DBM
    try:
        return float(t)
    except ValueError:
        return None


def parse_table(output):
    """Arista / IOS-XE tables:  Port  Temp  Voltage  Current  Tx-power  Rx-power ..."""
    rows = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 6 and re.match(r"^[A-Za-z][\w-]*[\d/.:]+$", parts[0]):
            nums = [_f(t) for t in parts[1:6]]
            if all(n is not None for n in nums):
                rows[parts[0]] = {"temp": nums[0], "tx": nums[3], "rx": nums[4]}
    return rows


def parse_blocks(output):
    """NX-OS ('Ethernet1/1' headers, 'Rx Power  -3.1 dBm') and Junos
    ('Physical interface: xe-0/0/0', 'Receiver signal average optical power : 0.4 mW / -3.9 dBm')."""
    rows, cur = {}, None
    for line in output.splitlines():
        m = re.match(r"^\s*Physical interface:\s*(\S+?),?\s*(?:,.*)?$", line) or re.match(r"^((?:Ethernet|Eth)\d[\w/.:]*)\s*$", line)
        if m:
            cur = m.group(1)
            rows.setdefault(cur, {"temp": None, "tx": None, "rx": None})
            continue
        if cur is None:
            continue
        r = rows[cur]
        # multi-lane optics (QSFP/CFP) print one value per lane: keep the WORST lane,
        # otherwise a dead lane hides behind the last (healthy) one.
        if (m := re.search(r"(?:Laser output power|Tx Power)[^\d\-]*(?:[\d.]+\s*mW\s*/\s*)?(-?\s*Inf|-?\d+(?:\.\d+)?)\s*dBm", line, re.I)):
            v = _f(m.group(1))
            if v is not None:
                r["tx"] = v if r["tx"] is None else min(r["tx"], v)
        elif (m := re.search(r"(?:Receiver signal average optical power|Rx Power)[^\d\-]*(?:[\d.]+\s*mW\s*/\s*)?(-?\s*Inf|-?\d+(?:\.\d+)?)\s*dBm", line, re.I)):
            v = _f(m.group(1))
            if v is not None:
                r["rx"] = v if r["rx"] is None else min(r["rx"], v)
        elif (m := re.search(r"(?:Module temperature|Temperature)\D*(-?\d+(?:\.\d+)?)\s*(?:degrees\s*)?C", line, re.I)):
            v = _f(m.group(1))
            if v is not None:
                r["temp"] = v if r["temp"] is None else max(r["temp"], v)
    return {k: v for k, v in rows.items() if v["rx"] is not None or v["tx"] is not None}


def parse_xr_optics(output):
    """IOS-XR 'show controllers optics 0/0/0/1' (single port)."""
    tx = re.search(r"(?:Actual\s+)?TX Power\s*[=:]\s*(-?\d+(?:\.\d+)?|-?\s*Inf)\s*dBm", output, re.I)
    rx = re.search(r"\bRX Power\s*[=:]\s*(-?\d+(?:\.\d+)?|-?\s*Inf)\s*dBm", output, re.I)
    tp = re.search(r"Temperature\s*[=:]\s*(-?\d+(?:\.\d+)?)", output, re.I)
    if not (tx or rx):
        return None
    return {"tx": _f(tx.group(1)) if tx else None, "rx": _f(rx.group(1)) if rx else None,
            "temp": _f(tp.group(1)) if tp else None}


_OPTICS_CMD = {
    "eos":  "show interfaces transceiver",
    "ios":  "show interfaces transceiver",
    "nxos": "show interface transceiver details",
    "junos": "show interfaces diagnostics optics",
}


def _xr_optic_ports(device):
    """IOS-XR only shows optics per controller, so ask only for physical ports."""
    states = store.get_interface_states(device["id"]) or {}
    ports = [n for n, st in states.items()
             if st != "admin-down" and re.match(r"^(?:Gig|Ten|Twenty|Forty|Hundred|FourHundred)\w*\d+/\d+/\d+/\d+$", n, re.I)]
    return ports[:24]


def collect_dom(device):
    """Return ({iface: {rx, tx, temp}}, note)."""
    k = _os_key(device)
    if k == "srl":
        return {}, "Optical (DOM) polling is not supported for Nokia SR Linux yet — use the manual/simulated readings or OTDR."
    if k == "xr":
        out = {}
        ports = _xr_optic_ports(device)
        _polled[device["id"]] = set(ports)
        for port in ports:
            num = re.sub(r"^[A-Za-z]+", "", port)
            try:
                r = parse_xr_optics(run_command(device, f"show controllers optics {num}") or "")
            except Exception:
                continue
            if r:
                out[port] = r
        return out, ("" if out else "No optics reported (virtual router, copper ports, or unsupported output).")
    raw = run_command(device, _OPTICS_CMD[k]) or ""
    rows = parse_table(raw) if k in ("eos", "ios") else parse_blocks(raw)
    if not rows and k in ("eos", "ios"):
        rows = parse_blocks(raw)
    return rows, ("" if rows else "No optics reported (virtual device, copper ports, or unsupported output).")


def raw_output(device, iface=None):
    k = _os_key(device)
    if k == "srl":
        return "(DOM polling is not implemented for SR Linux)"
    if k == "xr":
        port = iface or (_xr_optic_ports(device) or [""])[0]
        return run_command(device, f"show controllers optics {re.sub(r'^[A-Za-z]+', '', port)}")
    return run_command(device, _OPTICS_CMD[k])


# ══════════════════════════════════════════════════════════════════════════════
#  Alert plumbing
# ══════════════════════════════════════════════════════════════════════════════
def _raise(device, sev, atype, iface, desc):
    if alert_policy.is_suppressed(device, atype):
        return None
    subtype = f"{atype}: {iface}"
    if store.alert_exists(device["id"], subtype):
        store.reset_counter(device["id"], f"_ok:{subtype}")
        return None
    if store.bump_counter(device["id"], f"_bad:{subtype}") < 2:      # must be seen twice in a row
        return None
    store.reset_counter(device["id"], f"_bad:{subtype}")
    alert = correlation.raise_alert({
        "device_id": device["id"], "device_name": device["name"], "severity": sev,
        "type": atype, "subtype": subtype, "interface": iface, "description": desc, "status": "new",
    })
    print(f"[OPTICAL] 🔴 {atype} on {device['name']} {iface}")
    _emit("alert:new", alert)
    return alert


def _clear(device, atype, iface, immediate=False):
    subtype = f"{atype}: {iface}"
    store.reset_counter(device["id"], f"_bad:{subtype}")
    for a in store.get_all_alerts():
        if a["device_id"] == device["id"] and a.get("subtype") == subtype and a["status"] != "resolved":
            if not immediate and store.bump_counter(device["id"], f"_ok:{subtype}") < store.ALERT_CLEAR_AFTER:
                continue
            store.reset_counter(device["id"], f"_ok:{subtype}")
            store.resolve_alert(a["id"])
            _emit("alert:resolved", {"id": a["id"]})
            print(f"[OPTICAL] ✅ Cleared {atype} on {device['name']} {iface}")


def _status_of(rx, tx, temp):
    if rx is not None and rx <= RX_LOS: return "no-light"
    if tx is not None and tx <= TX_OFF: return "crit"
    if (rx is not None and rx <= RX_CRIT) or (temp is not None and temp >= TEMP_CRIT): return "crit"
    if (rx is not None and rx <= RX_WARN) or (rx is not None and rx >= RX_HIGH) or (tx is not None and tx <= TX_LOW) or (temp is not None and temp >= TEMP_WARN): return "warn"
    return "ok"


def ingest_reading(device, iface, rx=None, tx=None, temp=None, simulated=False):
    """Store one optic reading and raise / clear alerts from it."""
    rx, tx, temp = _clean_power(rx), _clean_power(tx), _clean_temp(temp)
    now = time.time()
    k = _key(device["id"], iface)
    lit = (rx is not None and rx > RX_LOS) or (tx is not None and tx > TX_OFF)
    na_reason = ""
    if not simulated:                              # simulated = the Simulate test tool: always judged
        if lit:
            _mark_lit(k)
        elif not _was_lit(k):
            na_reason = "No optic / never carried light (unused or virtual port)"
        if not na_reason and (store.get_interface_states(device["id"]) or {}).get(iface) == "admin-down":
            na_reason = "Port is administratively shut down"
    with _lock:
        r = _readings.setdefault(k, {"history": deque(maxlen=60)})
        prior = [h[1] for h in r["history"] if h[1] is not None]
        r.update({"device_id": device["id"], "device_name": device["name"], "interface": iface,
                  "rx": rx, "tx": tx, "temp": temp, "updated": datetime.utcnow().isoformat(),
                  "ts": now, "simulated": simulated})
        _missing.pop(k, None)
        r["history"].append((now, rx))
        r["status"] = "na" if na_reason else _status_of(rx, tx, temp)
        r["note"] = na_reason

    if na_reason:                                  # not a fault: show it, never alarm, close old alarms
        for atype in _DOM_TYPES:
            _clear(device, atype, iface, immediate=True)
        _emit("optical:update", {"device_id": device["id"], "interface": iface})
        return

    active = {}
    if rx is not None:
        if rx <= RX_LOS:
            active["Optical Signal Lost (LOS)"] = ("P1",
                f"No light received on {iface} of {device['name']} (Rx {rx:.1f} dBm). Likely a fibre cut, unplugged or "
                f"damaged patch cable, or the far-end laser is off. Check the latest OTDR result to locate the break.")
        elif rx <= RX_CRIT:
            active["Optical Rx Power Critical"] = ("P2",
                f"Rx power on {iface} of {device['name']} is {rx:.1f} dBm (critical below {RX_CRIT:g}). The fibre or "
                f"connector is badly degraded and the link is close to failing.")
        elif rx <= RX_WARN:
            active["Optical Rx Power Low"] = ("P3",
                f"Rx power on {iface} of {device['name']} is {rx:.1f} dBm (warning below {RX_WARN:g}). Clean/inspect "
                f"the connectors and check for a bent or damaged fibre.")
        if len(prior) >= 5 and rx > RX_LOS:
            base = statistics.median(prior[-20:])
            if base - rx >= DROP_DB:
                active["Optical Power Degrading"] = ("P3",
                    f"Rx power on {iface} of {device['name']} dropped {base - rx:.1f} dB (from about {base:.1f} to "
                    f"{rx:.1f} dBm). Typical of a dirty or loose connector, a tight bend or a stressed fibre — fix it "
                    f"before it becomes an outage.")
    if rx is not None and rx >= RX_HIGH:
        active["Optical Rx Power High"] = ("P3",
            f"Rx power on {iface} of {device['name']} is {rx:.1f} dBm (overload above {RX_HIGH:g}). Too much light for "
            f"this receiver — usually a short link with a long-reach optic. Fit an optical attenuator (or a lower-power "
            f"optic); left alone it causes errors and can damage the receiver.")
    # "Optical Tx Laser Off" (Tx at/below TX_OFF) no longer raises an alarm or ticket.
    # The type stays in _DOM_TYPES so any old open alert auto-resolves.
    if tx is not None and TX_OFF < tx <= TX_LOW:
        active["Optical Tx Power Low"] = ("P2",
            f"Transmit power on {iface} of {device['name']} is {tx:.1f} dBm (below {TX_LOW:g}). The transceiver laser is "
            f"weakening — replace the optic.")
    if temp is not None and temp >= TEMP_WARN:
        active["Transceiver Temperature High"] = ("P2" if temp >= TEMP_CRIT else "P3",
            f"Transceiver on {iface} of {device['name']} is {temp:.0f} °C (warning {TEMP_WARN:g}, critical {TEMP_CRIT:g}). "
            f"Check airflow / fans and the optic.")

    for atype in _DOM_TYPES:
        if atype in active:
            sev, desc = active[atype]
            if atype in ("Optical Signal Lost (LOS)", "Optical Rx Power Critical", "Optical Rx Power Low"):
                try:                      # name the most likely cause using both ends of the link
                    dg = diagnose(device, iface)
                    if dg["verdict"] not in ("healthy", "no-data"):
                        desc += f" Probable cause: {dg['cause']} ({dg['confidence']} confidence)."
                except Exception:
                    pass
            _raise(device, sev, atype, iface, desc)
        else:
            _clear(device, atype, iface)
    _emit("optical:update", {"device_id": device["id"], "interface": iface})


def run_optical_cycle():
    """Scheduler entry point: poll DOM on every reachable device + expire flap alerts."""
    for device in store.get_all_devices():
        name = device["name"]
        if not device.get("ssh_user"):
            _report[name] = {"count": 0, "note": "No SSH credentials"}
            continue
        if optics_disabled(device):
            _forget_device(device)
            _report[name] = {"count": 0, "note": "Virtual / lab device — optical monitoring is off (no_optics / simulated)."}
            continue
        if device.get("status") == "down":
            _report[name] = {"count": 0, "note": "Device is down"}
            continue
        try:
            rows, note = collect_dom(device)
        except Exception as e:
            _report[name] = {"count": 0, "note": f"Command failed: {str(e).splitlines()[0][:120]}"}
            continue
        _report[name] = {"count": len(rows), "note": note}
        for iface, v in rows.items():
            ingest_reading(device, iface, v.get("rx"), v.get("tx"), v.get("temp"))
        try:
            _check_missing(device, rows)
        except Exception as e:
            print(f"[OPTICAL] missing-optic check failed on {name}: {e}")
        if rows:
            with _lock:
                mine = [r for r in _readings.values() if r.get("device_id") == device["id"] and not r.get("simulated")]
            if mine and all(r.get("status") == "na" for r in mine):
                _report[name] = {"count": len(rows), "note": "No port has ever carried light — looks like a virtual "
                                 "platform. Nothing is alarmed (set no_optics: true in devices.yaml to hide it)."}
    _expire_flap_alerts()


def _check_missing(device, rows):
    """An optic that used to report and now does not (pulled, failed to initialise,
    or the module died) must not just keep showing its last good reading.
    Only judged when the device still reports other optics (or, on IOS-XR, was
    asked about that port), so an unsupported/empty answer is never read as 'removed'."""
    with _lock:
        known = [(k, r) for k, r in _readings.items()
                 if r.get("device_id") == device["id"] and not r.get("simulated") and r.get("status") != "na"]
    polled = _polled.get(device["id"])               # IOS-XR: ports we actually asked about
    if polled is None and not rows:
        return
    for k, r in known:
        iface = r["interface"]
        if iface in rows or (polled is not None and iface not in polled):
            continue
        with _lock:
            n = _missing[k] = _missing.get(k, 0) + 1
        if n >= MISSING_CYCLES:
            _raise(device, "P2", "Transceiver Not Reporting", iface,
                   f"{iface} on {device['name']} stopped reporting optical (DOM) data after reporting before "
                   f"(last Rx {r.get('rx')} dBm, Tx {r.get('tx')} dBm). The optic was probably removed, is not "
                   f"seated properly, or the module has failed. Check the cage/transceiver on site.")


# ══════════════════════════════════════════════════════════════════════════════
#  Link flapping
# ══════════════════════════════════════════════════════════════════════════════
def record_interface_change(device, iface, prev, state):
    """Called by the poller on every confirmed interface state change."""
    if prev not in ("up", "down") or state not in ("up", "down"):
        return
    now = time.time()
    with _lock:
        q = _flaps.setdefault(_key(device["id"], iface), deque(maxlen=50))
        q.append(now)
        recent = [t for t in q if now - t <= FLAP_WINDOW]
    if len(recent) >= FLAP_COUNT:
        atype, subtype = "Link Flapping", f"Link Flapping: {iface}"
        if not store.alert_exists(device["id"], subtype):
            alert = correlation.raise_alert({
                "device_id": device["id"], "device_name": device["name"], "severity": "P2",
                "type": atype, "subtype": subtype, "interface": iface, "status": "new",
                "description": (f"{iface} on {device['name']} changed state {len(recent)} times in the last "
                                f"{FLAP_WINDOW // 60} minutes. Intermittent up/down usually means a damaged or dirty "
                                f"fibre connector, a marginal cable or a failing optic."),
            })
            print(f"[OPTICAL] 🔴 Link flapping on {device['name']} {iface}")
            _emit("alert:new", alert)


def _expire_flap_alerts():
    now = time.time()
    for a in store.get_all_alerts():
        if a["type"] != "Link Flapping":
            continue
        q = _flaps.get(_key(a["device_id"], a.get("interface", "")), [])
        if sum(1 for t in q if now - t <= FLAP_WINDOW) < FLAP_COUNT:
            store.resolve_alert(a["id"])
            _emit("alert:resolved", {"id": a["id"]})


# ══════════════════════════════════════════════════════════════════════════════
#  OTDR results
# ══════════════════════════════════════════════════════════════════════════════
_OTDR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "instance", "otdr_results.json")
_otdr_lock = threading.Lock()


def _load_otdr():
    try:
        with open(_OTDR_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save_otdr(items):
    os.makedirs(os.path.dirname(_OTDR_PATH), exist_ok=True)
    with open(_OTDR_PATH, "w") as f:
        json.dump(items[-200:], f, indent=2)


def get_otdr_results(limit=40):
    with _otdr_lock:
        return list(reversed(_load_otdr()))[:limit]


def delete_otdr_result(rid):
    with _otdr_lock:
        items = _load_otdr()
        kept = [i for i in items if i["id"] != rid]
        if len(kept) == len(items):
            return False
        _save_otdr(kept)
        return True


def _peer_of(device_id, iface):
    """Far-end device name for this link (LLDP or manual topology), if known."""
    try:
        from services import topology as topo
        for e in list(store.get_topology()["edges"]) + topo.get_manual_links():
            if e.get("a_device_id") == device_id and (not iface or e.get("a_iface") in ("", iface)):
                return e.get("b_device_name")
            if e.get("b_device_id") == device_id and (not iface or e.get("b_iface") in ("", iface)):
                return e.get("a_device_name")
    except Exception:
        pass
    return None


def _num(v, name, required=False):
    if v in (None, ""):
        if required:
            raise ValueError(f"{name} is required")
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")


def _analyse(res, ref):
    """Turn a trace into findings: [{'level': 'crit'|'warn', 'kind', 'distance_km', 'text'}]."""
    findings = []
    length = res["length_km"]
    expected = res.get("expected_length_km") or (ref or {}).get("length_km")

    for e in res["events"]:
        d, loss, refl, typ = e.get("distance_km"), e.get("loss_db"), e.get("reflectance_db"), (e.get("type") or "").lower()
        if typ in ("break", "cut", "fracture", "fibre break", "fiber break"):
            findings.append({"level": "crit", "kind": "break", "distance_km": d,
                             "text": f"Fibre break at {d:g} km" if d is not None else "Fibre break"})
        elif loss is not None and loss >= OTDR_EVENT_WARN_DB:
            findings.append({"level": "crit" if loss >= OTDR_EVENT_CRIT_DB else "warn", "kind": "loss", "distance_km": d,
                             "text": f"High-loss {typ or 'event'} at {d:g} km ({loss:.2f} dB)" if d is not None else f"High-loss event ({loss:.2f} dB)"})
        if refl is not None and refl > OTDR_REFLECT_DB and typ not in ("end", "break", "cut"):
            findings.append({"level": "warn", "kind": "reflectance", "distance_km": d,
                             "text": f"High reflectance at {d:g} km ({refl:.0f} dB) — bad or dirty connector" if d is not None else f"High reflectance ({refl:.0f} dB)"})

    if not any(f["kind"] == "break" for f in findings) and expected and length is not None and length < expected - max(0.2, expected * 0.02):
        findings.append({"level": "crit", "kind": "break", "distance_km": length,
                         "text": f"Trace ends at {length:g} km but the fibre should be {expected:g} km — break at about {length:g} km"})

    if ref and res.get("total_loss_db") is not None and ref.get("total_loss_db") is not None:
        inc = res["total_loss_db"] - ref["total_loss_db"]
        if inc >= OTDR_LOSS_INC_WARN:
            findings.append({"level": "crit" if inc >= OTDR_LOSS_INC_CRIT else "warn", "kind": "degradation", "distance_km": None,
                             "text": f"Total loss is {inc:.1f} dB higher than the reference trace"})
    return findings


def add_otdr_result(data):
    """Validate + store an OTDR result, and raise / clear tickets from it."""
    device = store.get_device(data.get("device_id") or "") or store.get_device_by_name(data.get("device_name") or "")
    if not device:
        raise ValueError("Unknown device — send device_id or device_name")
    iface = (data.get("interface") or "").strip()

    events = []
    for e in data.get("events") or []:
        events.append({"type": (e.get("type") or "event").strip(), "distance_km": _num(e.get("distance_km"), "event distance"),
                       "loss_db": _num(e.get("loss_db"), "event loss"), "reflectance_db": _num(e.get("reflectance_db"), "reflectance")})
    events.sort(key=lambda e: (e["distance_km"] is None, e["distance_km"] or 0))

    res = {
        "id": str(uuid.uuid4()), "device_id": device["id"], "device_name": device["name"], "interface": iface,
        "fibre_id": (data.get("fibre_id") or "").strip(),
        "peer": _peer_of(device["id"], iface),
        "tested_at": data.get("tested_at") or datetime.utcnow().isoformat(),
        "received_at": datetime.utcnow().isoformat(),
        "source": (data.get("source") or "manual").strip(),
        "wavelength_nm": _num(data.get("wavelength_nm"), "wavelength"),
        "length_km": _num(data.get("length_km"), "length_km", required=True),
        "expected_length_km": _num(data.get("expected_length_km"), "expected_length_km"),
        "total_loss_db": _num(data.get("total_loss_db"), "total_loss_db"),
        "events": events,
    }

    with _otdr_lock:
        items = _load_otdr()
        same = [i for i in items if i["device_id"] == device["id"] and i["interface"] == iface]
        ref = next((i for i in same if i.get("is_reference")), None) or next((i for i in same if i.get("status") == "pass"), None)
        findings = _analyse(res, ref)
        res["findings"] = findings
        res["status"] = "fail" if any(f["level"] == "crit" for f in findings) else "degraded" if findings else "pass"
        res["is_reference"] = bool(data.get("reference")) or (ref is None and res["status"] == "pass")
        res["reference_id"] = ref["id"] if ref else None
        if data.get("reference"):
            for i in same:
                i["is_reference"] = False
        items.append(res)
        _save_otdr(items)

    _apply_otdr_alert(device, iface, res)
    _emit("optical:otdr", {"id": res["id"], "status": res["status"]})
    return res


def _apply_otdr_alert(device, iface, res):
    where = f"{iface} on {device['name']}" if iface else device["name"]
    toward = f" toward {res['peer']}" if res.get("peer") else ""
    # a new test supersedes older OTDR alerts for this fibre
    for atype in _OTDR_TYPES:
        _clear(device, atype, iface or "-", immediate=True)
    if res["status"] == "pass":
        return
    brk = next((f for f in res["findings"] if f["kind"] == "break"), None)
    lines = "; ".join(f["text"] for f in res["findings"])
    if brk:
        atype, sev = "Fibre Cut (OTDR)", "P1"
        loc = brk["distance_km"]
        desc = (f"OTDR test on {where} found a FIBRE BREAK"
                + (f" at about {loc:g} km from {device['name']}{toward}" if loc is not None else "")
                + f". Findings: {lines}. Dispatch a repair crew to that distance (check the route map for the exact splice/pole).")
    elif res["status"] == "fail":
        atype, sev = "Fibre Fault (OTDR)", "P2"
        desc = f"OTDR test on {where}{toward} found a serious fault: {lines}. Inspect/clean/re-splice at the indicated distance."
    else:
        atype, sev = "Fibre Degradation (OTDR)", "P3"
        desc = f"OTDR test on {where}{toward} shows degradation: {lines}. Plan maintenance before it causes an outage."
    subtype = f"{atype}: {iface or '-'}"
    alert = correlation.raise_alert({
        "device_id": device["id"], "device_name": device["name"], "severity": sev, "type": atype,
        "subtype": subtype, "interface": iface, "description": desc, "status": "new",
    })
    res["alert_id"] = alert["id"] if alert else None
    print(f"[OPTICAL] 🔴 {atype} — {where}")
    _emit("alert:new", alert)


# ══════════════════════════════════════════════════════════════════════════════
#  Probable-cause diagnosis — "what exactly is wrong with this fibre?"
# ══════════════════════════════════════════════════════════════════════════════
def _peer_end(device_id, iface):
    """(peer_device, peer_iface) for a link, from LLDP / manual topology, or (None, '')."""
    try:
        from services import topology as topo
        for e in list(store.get_topology()["edges"]) + topo.get_manual_links():
            if e.get("a_device_id") == device_id and e.get("a_iface") in ("", iface, None):
                pid, pif, pname = e.get("b_device_id"), e.get("b_iface") or "", e.get("b_device_name")
            elif e.get("b_device_id") == device_id and e.get("b_iface") in ("", iface, None):
                pid, pif, pname = e.get("a_device_id"), e.get("a_iface") or "", e.get("a_device_name")
            else:
                continue
            dev = (store.get_device(pid) if pid else None) or (store.get_device_by_name(pname) if pname else None)
            if dev:
                return dev, pif
    except Exception:
        pass
    return None, ""


def _reading_for(device_id, iface):
    with _lock:
        r = _readings.get(_key(device_id, iface))
        if r is None and iface:
            low = iface.lower()
            r = next((v for v in _readings.values() if v.get("device_id") == device_id
                      and v["interface"].lower() == low), None)
        return dict(r) if r else None


def diagnose(device, iface):
    """Combine this end's light levels, the far end's, the link state, flap history
    and the latest OTDR trace into ONE plain-language cause + what to do.
    Returns {"verdict", "cause", "confidence", "evidence": [...], "actions": [...]}."""
    local = _reading_for(device["id"], iface)
    peer_dev, peer_if = _peer_end(device["id"], iface)
    peer = _reading_for(peer_dev["id"], peer_if) if peer_dev and peer_if else None
    state = (store.get_interface_states(device["id"]) or {}).get(iface)
    ev, acts = [], []

    if not local:
        return {"verdict": "no-data", "cause": "No optical reading for this interface yet.", "confidence": "none",
                "evidence": [], "actions": ["Run a poll (Optical tab → Poll now) or check that the optic supports DOM."]}

    if local.get("status") == "na":
        return {"verdict": "not-applicable", "cause": local.get("note") or "No optic on this port.",
                "confidence": "high", "evidence": [], "actions": []}

    rx, tx, temp = local.get("rx"), local.get("tx"), local.get("temp")
    prx = peer.get("rx") if peer else None
    ptx = peer.get("tx") if peer else None
    where = f"{iface} on {device['name']}"
    far = f"{peer_dev['name']} {peer_if}" if peer_dev else "the far end"
    if rx is not None: ev.append(f"Local Rx {rx:.1f} dBm")
    if tx is not None: ev.append(f"Local Tx {tx:.1f} dBm")
    if state: ev.append(f"Interface state: {state}")
    if peer:
        ev.append(f"Far end ({far}): Rx {prx if prx is not None else 'n/a'} dBm, Tx {ptx if ptx is not None else 'n/a'} dBm")
    else:
        ev.append("Far-end optic reading not available (no LLDP/manual link, or it does not report DOM)")

    otdr = next((o for o in get_otdr_results(200) if o["device_id"] == device["id"] and o["interface"] == iface), None)
    brk = next((f for f in (otdr or {}).get("findings", []) if f["kind"] == "break"), None) if otdr else None
    with _lock:
        flaps = len([t for t in _flaps.get(_key(device["id"], iface), []) if time.time() - t <= FLAP_WINDOW])

    def out(verdict, cause, conf):
        return {"verdict": verdict, "cause": cause, "confidence": conf, "evidence": ev, "actions": acts}

    if tx is not None and tx <= TX_OFF:
        acts += [f"Check {where} is not shut down / disabled in config.", "Reseat the transceiver, then replace it if Tx stays dark."]
        return out("local-laser-dead", f"The transmitter on {where} is not emitting light — local optic failure or port disabled.", "high")

    if rx is not None and rx <= RX_LOS:
        if brk:
            d = brk.get("distance_km")
            ev.append(f"Latest OTDR trace shows a break" + (f" at {d:g} km" if d is not None else ""))
            acts += [f"Send a repair crew to about {d:g} km from {device['name']}." if d is not None else "Send a repair crew to the OTDR break location.",
                     "After splicing, re-run the OTDR and compare with the reference trace."]
            return out("fibre-cut", f"Fibre cut confirmed: no light at {where} and OTDR located a break.", "high")
        if ptx is not None and ptx > TX_OFF:
            acts += ["Run an OTDR from this end to find the break distance.", f"Inspect patch cords/connectors at both ends ({where} and {far}) first.",
                     "Check for planned fibre work or a dug-up duct on the route."]
            return out("fibre-cut-or-disconnect",
                       f"Far end is transmitting normally but nothing arrives at {where}: fibre cut, unplugged or badly damaged "
                       f"cable/connector between the two optics.", "high" if peer else "medium")
        if ptx is not None and ptx <= TX_OFF:
            acts += [f"Fix the transmitter on {far} (shut down? failed optic?).", "Then re-check the light levels here."]
            return out("far-end-laser-off", f"No light at {where} because the far end ({far}) is not transmitting.", "high")
        acts += [f"Look at {far}: is its Tx on? (its reading is unavailable).", "Run an OTDR to separate a cut fibre from a dead far-end laser.",
                 "Check the patch cord and connector at this end."]
        return out("no-light-unknown-side", f"No light received at {where}; the far-end reading is unavailable, so a fibre cut and a dead far-end laser cannot be told apart yet.", "low")

    if rx is not None and rx >= RX_HIGH:
        acts += ["Fit an optical attenuator (e.g. 3–10 dB) at the receiver, or use a lower-power/shorter-reach optic."]
        return out("rx-overload", f"Receiver at {where} is overloaded ({rx:.1f} dBm) — too much light for a short link.", "high")

    if rx is not None and rx <= RX_WARN:
        if brk or (otdr and otdr.get("status") in ("fail", "degraded")):
            acts += ["Fix the fault the OTDR located (clean/re-splice at the indicated distance)."]
            return out("fibre-loss", f"Low light at {where} matches an OTDR-reported fibre fault.", "high")
        if ptx is not None and ptx > TX_LOW and ptx - rx >= 8:
            acts += ["Clean both connector end-faces (IEC wipes / one-click cleaner) and re-seat.", "Inspect the patch panel and any tight bends; run an OTDR if cleaning does not restore the level."]
            return out("excess-path-loss", f"Far end transmits {ptx:.1f} dBm but only {rx:.1f} dBm arrives — about {ptx - rx:.0f} dB lost in the fibre path (dirty/loose connector, bend or bad splice).", "high")
        if ptx is not None and ptx <= TX_LOW:
            acts += [f"Replace the optic on {far} (weak laser)."]
            return out("far-end-laser-weak", f"Light is low because the far end ({far}) transmits weakly ({ptx:.1f} dBm).", "medium")
        acts += ["Clean connectors at both ends and re-seat the optic.", "Compare with the far end's Tx and run an OTDR if it stays low."]
        return out("low-light", f"Rx at {where} is low ({rx:.1f} dBm): dirty connector, bend or ageing fibre — far-end Tx unknown.", "medium")

    if tx is not None and tx <= TX_LOW:
        acts += [f"Replace the optic in {where} (laser weakening)."]
        return out("local-laser-weak", f"Local transmitter at {where} is weak ({tx:.1f} dBm).", "medium")

    if temp is not None and temp >= TEMP_WARN:
        acts += ["Check chassis fans / airflow and the optic's cage; replace the optic if the temperature stays high."]
        return out("optic-overheating", f"Transceiver at {where} is running hot ({temp:.0f} °C).", "medium")

    if flaps >= 2 or state == "down":
        acts += ["Clean and re-seat both connectors; swap the patch cord.", "Check for a marginal optic: swap it with a known-good one."]
        return out("intermittent-link",
                   (f"{where} is flapping ({flaps} state changes recently) while light levels look normal" if flaps >= 2
                    else f"{where} is down although light levels look normal")
                   + " — suspect a marginal connector, cable or optic, or a config/speed mismatch at the far end.", "medium")

    return out("healthy", f"No optical fault found on {where}: levels are within limits.", "high")


# ══════════════════════════════════════════════════════════════════════════════
#  Read side for the UI
# ══════════════════════════════════════════════════════════════════════════════
def get_state():
    rank = {"no-light": 0, "crit": 1, "warn": 2, "ok": 3, "na": 4}
    with _lock:
        rows = []
        for r in _readings.values():
            age = max(0, int(time.time() - r.get("ts", time.time())))
            rows.append({k: v for k, v in r.items() if k not in ("history", "ts")} |
                        {"age_s": age, "stale": (not r.get("simulated")) and r.get("status") != "na" and age > max(180, 3 * POLL_SECONDS)} |
                        {"history": [h[1] for h in r["history"] if h[1] is not None][-30:]})
    rows.sort(key=lambda r: (rank.get(r["status"], 9), r["device_name"], r["interface"]))
    return {"interfaces": rows, "otdr": get_otdr_results(), "thresholds": THRESHOLDS, "report": dict(_report)}
