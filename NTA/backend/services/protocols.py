"""
Protocol monitoring — services/protocols.py

Closes the blind spots of the original BGP/OSPF/LLDP checks:

  * Other protocols ........ IS-IS, MPLS/LDP, BFD sessions are now checked, and
                             the route table is watched (total + per-protocol
                             prefix count against a learned baseline, plus an
                             optional list of routes that MUST be present).
  * Never-been-up neighbors  Neighbor memory is saved to disk (survives a
                             backend restart) and devices.yaml may list the
                             neighbors that are *expected*. An expected
                             neighbor that is not up raises an alert even if
                             this app never saw it working.
                             OSPF interfaces that are up but have no
                             adjacency at all are flagged too.
  * Very short flaps ....... Detected WITHOUT syslog by reading the device's own
                             counters on every check: neighbor uptime that is
                             smaller than the time since the last check, or a
                             state-change / flap counter that went up. A flap
                             alert is held open for FLAP_HOLD_SECONDS so it is
                             not raised and cleared in the same breath.
  * Silent failures ........ If SSH fails, or the device returns nothing /
                             a CLI error, N times in a row, a
                             "Monitoring Check Failed" alert is raised instead
                             of the check being skipped quietly.

Everything is driven by one `Cycle` object per device per routing cycle, which
services/health.py creates (see health.check_routing). The module is
self-contained: raise/clear/run callbacks are injected so it can be tested
without a device or a database.
"""
import os
import re
import json
import time
import threading
from typing import Callable, Optional

# ── Tunables (all overridable from .env) ─────────────────────────────────────
SHORT_FLAP_SLACK   = float(os.getenv("SHORT_FLAP_SLACK_SECONDS", "2"))
FLAP_HOLD_SECONDS  = int(os.getenv("FLAP_HOLD_SECONDS", "120"))
CHECK_FAIL_AFTER   = int(os.getenv("CHECK_FAIL_AFTER", "3"))
ROUTE_TOLERANCE_PCT = float(os.getenv("ROUTE_COUNT_TOLERANCE_PCT", "5"))
ROUTE_MIN_DELTA    = int(os.getenv("ROUTE_COUNT_MIN_DELTA", "1"))
ROUTE_LEARN_SAMPLES = int(os.getenv("ROUTE_LEARN_SAMPLES", "3"))
MAX_EXPECTED_ROUTES = int(os.getenv("MAX_EXPECTED_ROUTES", "25"))
UNSUPPORTED_RETRY_SECONDS = int(os.getenv("UNSUPPORTED_RETRY_SECONDS", "3600"))

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEMORY_PATH = os.getenv("PROTOCOL_MEMORY_FILE",
                        os.path.join(_BACKEND_DIR, "instance", "protocol_memory.json"))

_now: Callable[[], float] = time.time     # tests replace this

# Alert types raised here (kept in one place so health.py / advice.py agree)
T_ISIS    = "IS-IS Adjacency Down"
T_LDP     = "LDP Session Down"
T_BFD     = "BFD Session Down"
T_BGPFLAP = "BGP Session Flap"
T_OSPFFLAP = "OSPF Adjacency Flap"
T_OSPFMISS = "OSPF Adjacency Missing"
T_EXPECTED = "Expected Neighbor Missing"
T_ROUTES  = "Route Table Change"
T_ROUTEMISS = "Route Missing"
T_BLIND   = "Monitoring Check Failed"
T_BGPPFX  = "BGP Prefix Loss"
BGP_PFX_DROP_PCT = float(os.getenv("BGP_PREFIX_DROP_PCT", "50"))   # sudden drop that counts as loss
NEW_ALERT_TYPES = (T_ISIS, T_LDP, T_BFD, T_BGPFLAP, T_OSPFFLAP, T_OSPFMISS,
                   T_EXPECTED, T_ROUTES, T_ROUTEMISS, T_BLIND, T_BGPPFX)

PROTO_LABEL = {"isis": "IS-IS", "ldp": "LDP", "bfd": "BFD", "bgp": "BGP", "ospf": "OSPF"}


# ═════════════════════════════════════════════════════════════════════════════
# Persistent memory
# ═════════════════════════════════════════════════════════════════════════════
class _Memory:
    """What this app has seen working, saved to a JSON file so a backend
    restart no longer forgets it."""

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict = {}
        self.dirty = False
        self._load()

    def _load(self):
        try:
            with open(self.path) as f:
                self.data = json.load(f)
        except FileNotFoundError:
            self.data = {}
        except Exception as e:          # corrupt file must never stop monitoring
            print(f"[PROTO] memory file unreadable ({e}) — starting empty")
            self.data = {}

    def dev(self, device_id: str) -> dict:
        with self.lock:
            d = self.data.setdefault(device_id, {})
            for k in ("neighbors", "routes", "last_check", "flap_until", "flap_text", "bgp_pfx"):
                d.setdefault(k, {})
            return d

    def touch(self):
        self.dirty = True

    def save(self):
        with self.lock:
            if not self.dirty:
                return
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(self.data, f)
                os.replace(tmp, self.path)          # atomic: never a half-written file
                self.dirty = False
            except Exception as e:
                print(f"[PROTO] could not save memory: {e}")


memory = _Memory(MEMORY_PATH)


# ── Public helpers used by health.py (OSPF / LLDP "seen" sets) ───────────────
def seen_keys(device_id: str, proto: str) -> set:
    """Neighbors that have been seen working (persisted)."""
    d = memory.dev(device_id)["neighbors"].get(proto, {})
    return {k for k, r in d.items() if r.get("ever_up")}


def mark_seen(device_id: str, proto: str, keys, iface_by_key: Optional[dict] = None):
    now = _now()
    seen = memory.dev(device_id)["neighbors"].setdefault(proto, {})
    for k in keys:
        rec = seen.setdefault(k, {"first_seen": now})
        if not rec.get("ever_up"):
            memory.touch()
        rec["ever_up"] = True
        rec["last_seen"] = now
        if iface_by_key and iface_by_key.get(k):
            rec["iface"] = iface_by_key[k]


def last_iface(device_id: str, proto: str, key: str) -> str:
    return memory.dev(device_id)["neighbors"].get(proto, {}).get(key, {}).get("iface", "")


def forget_neighbor(device_id: str, proto: str, key: str) -> bool:
    """Operator says 'this neighbor was removed on purpose'."""
    d = memory.dev(device_id)["neighbors"].get(proto, {})
    if key in d:
        del d[key]
        memory.touch()
        memory.save()
        return True
    return False


def accept_route_baseline(device_id: str, current: Optional[dict] = None) -> dict:
    """Operator says 'the current route count is the new normal'."""
    r = memory.dev(device_id)["routes"]
    if current is None:
        current = r.get("last") or {}
    if current:
        r["baseline"] = {"total": current.get("total"), "by_proto": dict(current.get("by_proto") or {})}
        r["samples"] = []
        memory.touch()
        memory.save()
    return r.get("baseline") or {}


def snapshot(device_id: str) -> dict:
    """Everything remembered about a device (for the API / debugging)."""
    d = memory.dev(device_id)
    return {"neighbors": d["neighbors"], "routes": d["routes"],
            "flap_until": d["flap_until"], "last_check": d["last_check"]}


# ═════════════════════════════════════════════════════════════════════════════
# Small parsing helpers
# ═════════════════════════════════════════════════════════════════════════════
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_IFACE_TOKEN = re.compile(r"^[A-Za-z][A-Za-z\-]*\d[\d/.:\-]*$")
_DURATION_TOKEN = re.compile(r"\b\d+:\d+:\d+\b|\b\d+[ywdhms](?:\d+[ywdhms])+\b|\b\d+[wd]\d+[dh]\b")
_UNITS = {"y": 31536000, "w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}

_CLI_ERROR_RE = re.compile(
    r"(invalid input|unknown command|unrecognized command|syntax error|incomplete command|"
    r"ambiguous command|% ?invalid|command not found|unsupported|not supported|"
    r"error: (?:syntax|command)|invalid command|bad command)", re.I)


def os_key(device: dict) -> str:
    dt = (device.get("device_type") or "").lower()
    if "junos" in dt or "juniper" in dt:
        return "junos"
    if "nxos" in dt or "nx-os" in dt:
        return "nxos"
    if "arista" in dt or "eos" in dt:
        return "eos"
    if "nokia" in dt or "srl" in dt:
        return "srl"
    if "xr" in dt:
        return "xr"
    return "ios"


def parse_duration(text) -> Optional[float]:
    """'00:05:12', '1d02h', '3w2d', '5m10s', '2d 03:12:44', '5:12' -> seconds."""
    if text is None:
        return None
    s = str(text).strip().lower()
    if not s or s in ("never", "-", "n/a"):
        return None
    total = 0.0
    m = re.match(r"^(?:(\d+)\s*d(?:ays?)?,?\s+)?(\d+):(\d+)(?::(\d+))?$", s)   # [Nd ]hh:mm[:ss]
    if m:
        days, a, b, c = m.groups()
        if c is None:                    # 'mm:ss' (JunOS short form)
            total = int(a) * 60 + int(b)
        else:
            total = int(a) * 3600 + int(b) * 60 + int(c)
        return float(total + (int(days) * 86400 if days else 0))
    parts = re.findall(r"(\d+)\s*([ywdhms])", s)
    if parts and re.sub(r"[\d\s,ywdhms]", "", s) == "":
        return float(sum(int(n) * _UNITS[u] for n, u in parts))
    return None


def looks_like_cli_error(output: str) -> bool:
    head = (output or "").strip()[:300]
    return bool(head) and bool(_CLI_ERROR_RE.search(head)) and len(head) < 300


def _worse(a: Optional[dict], b: dict) -> dict:
    """When one neighbor appears on several lines (L1/L2), keep the worse one."""
    if a is None:
        return b
    if a["up"] and not b["up"]:
        return b
    return a


# ── IS-IS ────────────────────────────────────────────────────────────────────
_ISIS_STATES = {"up", "down", "init", "initializing", "failed", "new", "rejected"}


def parse_isis(output: str, osk: str) -> dict:
    res: dict = {}
    for line in (output or "").splitlines():
        s = line.strip()
        if not s or s.lower().startswith(("system", "interface", "tag", "instance", "iso", "---", "isis", "is-is", "total")):
            continue
        parts = s.split()
        idx = next((i for i, p in enumerate(parts) if p.lower() in _ISIS_STATES), None)
        if idx is None or len(parts) < 3:
            continue
        state = parts[idx].lower()
        if osk == "junos":
            iface, sysid = parts[0], parts[1]
        elif osk == "nxos":
            sysid, iface = parts[0], parts[-1]
        elif osk == "eos":
            if len(parts) < 5:
                continue
            sysid, iface = parts[2], parts[4]
        else:
            sysid, iface = parts[0], parts[1]
        res[sysid] = _worse(res.get(sysid), {"up": state == "up", "state": state, "iface": iface,
                                              "uptime": None, "changes": None})
    return res


# ── LDP ──────────────────────────────────────────────────────────────────────
def parse_ldp(output: str, osk: str) -> dict:
    res: dict = {}
    out = output or ""
    if "Peer LDP Ident" in out:                                   # IOS / IOS-XE / NX-OS
        for b in re.split(r"(?m)^\s*(?=Peer LDP Ident:)", out):
            m = re.match(r"\s*Peer LDP Ident:\s*(\d+\.\d+\.\d+\.\d+):\d+", b)
            if not m:
                continue
            st = re.search(r"State:\s*(\w+)", b)
            up_t = re.search(r"Up time:\s*([^\n;]+)", b)
            ifc = re.search(r"(?m)^\s+([A-Za-z][\w\-/.:]*\d[\w\-/.:]*),\s*Src IP addr", b)
            state = (st.group(1) if st else "unknown").lower()
            res[m.group(1)] = {"up": state in ("oper", "operational"), "state": state,
                               "iface": ifc.group(1) if ifc else "",
                               "uptime": parse_duration(up_t.group(1).strip()) if up_t else None,
                               "changes": None}
        return res
    for line in out.splitlines():                                  # IOS-XR brief / JunOS session
        s = line.strip()
        m = re.match(r"^(\d+\.\d+\.\d+\.\d+)(?::\d+)?\s+(.*)$", s)
        if not m:
            continue
        peer, rest = m.groups()
        words = rest.split()
        if osk == "junos" or (words and words[0].lower() in
                              ("operational", "nonexistent", "initialized", "openrec", "opensent", "connecting")):
            state = (words[0] if words else "unknown").lower()
            res[peer] = {"up": state == "operational", "state": state, "iface": "",
                         "uptime": None, "changes": None}
        else:                                                      # XR brief lists only operational peers
            d = _DURATION_TOKEN.search(rest)
            res[peer] = {"up": True, "state": "operational", "iface": "",
                         "uptime": parse_duration(d.group(0)) if d else None, "changes": None}
    return res


# ── BFD ──────────────────────────────────────────────────────────────────────
_BFD_STATES = {"up", "down", "init", "admindown"}


def parse_bfd(output: str, osk: str) -> dict:
    res: dict = {}
    for line in (output or "").splitlines():
        parts = line.split()
        ips = _IPV4.findall(line)
        if not ips or len(parts) < 3:
            continue
        states = [p.lower() for p in parts if p.lower() in _BFD_STATES]
        if not states:
            continue
        state = states[-1]
        peer = ips[1] if (osk == "nxos" and len(ips) > 1) else ips[0]
        iface = next((p for p in parts if _IFACE_TOKEN.match(p) and not _IPV4.fullmatch(p)), "")
        res[peer] = _worse(res.get(peer), {"up": state == "up", "state": state, "iface": iface,
                                            "uptime": None, "changes": None})
    return res


# ── BGP (uptime / flap counter only; session-down logic stays in health.py) ──
def parse_bgp_peers(output: str, osk: str) -> dict:
    res: dict = {}
    for line in (output or "").splitlines():
        parts = line.split()
        if len(parts) < 8:
            continue
        peer = parts[0]
        if not (re.fullmatch(r"\d+\.\d+\.\d+\.\d+", peer) or (":" in peer and re.fullmatch(r"[0-9a-fA-F:.]+", peer))):
            continue
        if osk == "junos":                                 # peer AS in out outq flaps last-up state
            if not parts[1].isdigit() or not parts[5].isdigit():
                continue
            established = parts[7].lower().startswith("estab")
            res[peer] = {"up": established, "state": parts[7], "iface": "",
                         "uptime": parse_duration(parts[6]), "changes": int(parts[5])}
        else:                                              # ...  Up/Down  State/PfxRcd
            if parts[-2].lower().startswith("estab"):      # EOS: 'Estab  5'
                res[peer] = {"up": True, "state": "Estab", "iface": "",
                             "uptime": parse_duration(parts[-3]), "changes": None}
            else:
                established = parts[-1].isdigit()
                res[peer] = {"up": established, "state": parts[-1], "iface": "",
                             "uptime": parse_duration(parts[-2]) if established else None,
                             "changes": None}
    return res


# ── BGP: every non-admin-down peer that is not Established + prefix counts ───
_BGP_ADMIN_RE = re.compile(r"admin|shutdown", re.I)


def parse_bgp_prefixes(output: str, osk: str) -> dict:
    """-> {peer: {"up": bool, "pfx": int|None, "admin_down": bool, "state": str}}.

    pfx = prefixes received from the peer (None when the platform does not show
    it per peer in the summary). Handles IOS / XR / NX-OS / EOS tables
    (last column is the prefix count when Established) and JunOS (the count is
    on the indented 'inet.0: Active/Received/Accepted/Damped' lines below the peer)."""
    res: dict = {}
    last_peer = None
    for line in (output or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        peer = parts[0]
        is_peer = len(parts) >= 8 and (re.fullmatch(r"\d+\.\d+\.\d+\.\d+", peer) or
                                       (":" in peer and re.fullmatch(r"[0-9a-fA-F:.]+", peer)))
        if not is_peer:
            if osk == "junos" and last_peer:
                m = re.match(r"^\s+[\w.\-]+:\s*(\d+)/(\d+)/(\d+)/(\d+)\s*$", line)
                if m and res[last_peer]["up"]:
                    res[last_peer]["pfx"] = (res[last_peer]["pfx"] or 0) + int(m.group(2))
            continue
        admin = bool(_BGP_ADMIN_RE.search(line))
        if osk == "junos":
            state = parts[7]
            up = state.lower().startswith("estab")
            res[peer] = {"up": up, "pfx": None, "admin_down": admin, "state": state}
        else:
            est = next((k for k in (len(parts) - 3, len(parts) - 2) if k > 0 and parts[k].lower().startswith("estab")), None)
            if est is not None:                                      # EOS: 'Estab  5' or 'Estab  5  5'
                nxt = parts[est + 1] if est + 1 < len(parts) else ""
                up, state, pfx = True, "Estab", (int(nxt) if nxt.isdigit() else None)
            elif parts[-1].isdigit():
                up, state, pfx = True, "Established", int(parts[-1])
            else:
                up, state, pfx = False, " ".join(parts[-2:]) if admin else parts[-1], None
            res[peer] = {"up": up, "pfx": pfx, "admin_down": admin and not up, "state": state}
        last_peer = peer
    return res


def bgp_down_peers(output: str, osk: str) -> list:
    """ALL peers that are down. A peer an operator shut down on purpose
    (Idle (Admin) / Shutdown) is not a fault and is left out."""
    return [p for p, i in parse_bgp_prefixes(output, osk).items() if not i["up"] and not i["admin_down"]]


def evaluate_bgp_prefixes(device: dict, current: dict) -> list:
    """Established sessions that lost routes: all prefixes gone, or a drop of
    BGP_PFX_DROP_PCT % or more since the last check. A peer that has never
    sent a prefix is not flagged (some peers are legitimately send-only).
    Returns problem strings."""
    mem = memory.dev(device["id"])["bgp_pfx"]
    problems = []
    for peer, i in current.items():
        if not i["up"] or i["pfx"] is None:
            continue
        prev = mem.get(peer)
        flagged = False
        if prev and prev > 0:
            if i["pfx"] == 0:
                flagged = True
                problems.append(f"neighbor {peer} is Established but now sends 0 prefixes (was {prev}) — its routes are gone")
            elif (prev - i["pfx"]) * 100.0 / prev >= BGP_PFX_DROP_PCT and prev - i["pfx"] >= 2:
                flagged = True
                problems.append(f"neighbor {peer} prefixes dropped from {prev} to {i['pfx']}")
        # the remembered value only moves while healthy, so a lost peer keeps alerting
        if i["pfx"] > 0 and not flagged and mem.get(peer) != i["pfx"]:
            mem[peer] = i["pfx"]
            memory.touch()
    return problems


# ── OSPF detail (uptime + state-change counter) ──────────────────────────────
def parse_ospf_detail(output: str, osk: str) -> dict:
    res: dict = {}
    out = output or ""
    if osk == "junos":
        cur = None
        for line in out.splitlines():
            m = re.match(r"^\s*(\d+\.\d+\.\d+\.\d+)\s+(\S+)\s+(\w+)\s+(\d+\.\d+\.\d+\.\d+)\s+\d+\s+\d+", line)
            if m:
                cur = m.group(1)
                res[cur] = {"up": m.group(3).lower() == "full", "state": m.group(3).lower(),
                            "iface": m.group(2), "uptime": None, "changes": None}
                continue
            u = re.match(r"^\s*Up\s+(\S+?),", line)
            if u and cur:
                res[cur]["uptime"] = parse_duration(u.group(1))
        return res
    for b in re.split(r"(?m)^\s*(?=Neighbor \d+\.\d+\.\d+\.\d+,)", out):
        m = re.match(r"\s*Neighbor (\d+\.\d+\.\d+\.\d+),", b)
        if not m:
            continue
        st = re.search(r"State is (\w+)(?:,\s*(\d+) state changes?)?", b)
        up_t = re.search(r"(?:Neighbor is up for|up for)\s+(\S+)", b)
        ifc = re.search(r"via interface\s+(\S+)", b)
        state = (st.group(1) if st else "unknown").lower()
        res[m.group(1)] = {"up": state == "full", "state": state,
                           "iface": ifc.group(1) if ifc else "",
                           "uptime": parse_duration(up_t.group(1)) if up_t else None,
                           "changes": int(st.group(2)) if st and st.group(2) else None}
    return res


# ── OSPF interface brief: interfaces that are up but have no neighbors ───────
def parse_ospf_iface_problems(output: str) -> list:
    """Return [iface, ...] where OSPF is running on a point-to-point / waiting
    interface but no neighbor (F/C = 0/0) was ever formed."""
    bad = []
    for line in (output or "").splitlines():
        m = re.search(r"\b(P2P|P2MP|WAIT)\b.*?\b(\d+)/(\d+)\s*$", line, re.I)
        if m and m.group(2) == "0" and m.group(3) == "0":
            iface = line.split()[0]
            if not re.match(r"(?i)^(lo|loopback)", iface):
                bad.append(iface)
    return bad


# ── Route table ──────────────────────────────────────────────────────────────
def parse_route_summary(output: str, osk: str) -> Optional[dict]:
    """-> {'total': int, 'by_proto': {name: int}} or None if unparsable."""
    out = output or ""
    by: dict = {}
    total = None

    if osk == "junos":
        in_inet0 = False
        for line in out.splitlines():
            t = re.match(r"^\s*(\S+\.\d+):\s+(\d+)\s+destinations,\s+(\d+)\s+routes\s+\((\d+)\s+active", line)
            if t:
                in_inet0 = t.group(1) == "inet.0"
                if in_inet0:
                    total = int(t.group(4))
                continue
            p = re.match(r"^\s+([\w\-]+):\s+(\d+)\s+routes,\s+(\d+)\s+active", line)
            if p and in_inet0:
                by[p.group(1).lower()] = int(p.group(3))
        return {"total": total, "by_proto": by} if total is not None else None

    if osk == "nxos":
        m = re.search(r"Total number of routes:\s*(\d+)", out)
        return {"total": int(m.group(1)), "by_proto": {}} if m else None

    is_eos_style = "Number Of Routes" in out or osk == "eos"
    for line in out.splitlines():
        s = line.strip()
        if is_eos_style:
            m = re.match(r"^([A-Za-z][A-Za-z0-9 \-/]*?)\s+(\d+)$", s)
            if m:
                name, n = m.group(1).strip().lower(), int(m.group(2))
                if name.startswith("total"):
                    total = n
                else:
                    by[name] = n
            continue
        m = re.match(r"^([A-Za-z][A-Za-z0-9 \-/]*?)\s+((?:\d+\s+){3,}\d+)\s*$", s)
        if not m:
            continue
        name = m.group(1).strip().lower()
        nums = [int(x) for x in m.group(2).split()]
        if osk == "xr":
            n = nums[-4] if len(nums) >= 4 else None
        else:                                           # IOS: networks + subnets
            n = (nums[-5] + nums[-4]) if len(nums) >= 5 else None
        if n is None:
            continue
        if name.startswith("total"):
            total = n
        else:
            by[name] = by.get(name, 0) + n
    if total is None and by:
        total = sum(by.values())
    if total is None:
        m = re.search(r"(?i)total[^\n\d]{0,40}(\d+)", out)
        total = int(m.group(1)) if m else None
    return {"total": total, "by_proto": by} if total is not None else None


_PREFIX_RE = re.compile(r"^[0-9a-fA-F:.]+(?:/\d{1,3})?$")


def route_lookup_command(osk: str, prefix: str) -> Optional[str]:
    if not _PREFIX_RE.match(prefix or ""):
        return None                                   # never send an unvalidated string to a device
    v6 = ":" in prefix
    if osk == "junos":
        return f"show route {prefix} exact"
    if osk == "xr":
        return f"show route ipv6 {prefix}" if v6 else f"show route {prefix}"
    if osk in ("ios", "nxos", "eos"):
        return f"show ipv6 route {prefix}" if v6 else f"show ip route {prefix}"
    return None


def route_missing(output: str, osk: str) -> bool:
    o = (output or "").strip().lower()
    if not o:
        return osk in ("junos", "eos")                # these print nothing for an absent route
    if any(s in o for s in ("not in table", "route not found", "no such route", "not found",
                            "% no matching route", "0 destinations", "network not in")):
        return True
    return False


# ═════════════════════════════════════════════════════════════════════════════
# Commands + diagnostics command sets for the new alert types
# ═════════════════════════════════════════════════════════════════════════════
CMDS = {
    "isis": {"ios": "show clns neighbors", "xr": "show isis neighbors", "nxos": "show isis adjacency",
             "junos": "show isis adjacency", "eos": "show isis neighbors"},
    "ldp":  {"ios": "show mpls ldp neighbor", "xr": "show mpls ldp neighbor brief", "nxos": "show mpls ldp neighbor",
             "junos": "show ldp session", "eos": "show mpls ldp neighbor"},
    "bfd":  {"ios": "show bfd neighbors", "xr": "show bfd session", "nxos": "show bfd neighbors",
             "junos": "show bfd session", "eos": "show bfd peers"},
    "ospf_detail": {"ios": "show ip ospf neighbor detail", "xr": "show ospf neighbor detail",
                    "nxos": "show ip ospf neighbor detail", "junos": "show ospf neighbor detail"},
    "ospf_iface":  {"ios": "show ip ospf interface brief", "xr": "show ospf interface brief",
                    "nxos": "show ip ospf interface brief", "junos": "show ospf interface brief"},
    "route_summary": {"ios": "show ip route summary", "xr": "show route summary", "nxos": "show ip route summary",
                      "junos": "show route summary", "eos": "show ip route summary"},
}

_ISIS_DIAG = {
    "junos": ["show isis adjacency", "show isis interface", "show log messages | match ISIS | last 30"],
    "nxos":  ["terminal length 0", "show isis adjacency", "show isis interface", "show logging | include ISIS | last 30"],
    "ios":   ["terminal length 0", "show clns neighbors", "show clns interface", "show logging | include CLNS|ISIS"],
    "xr":    ["terminal length 0", "show isis neighbors", "show isis interface", "show logging last 30"],
}
_LDP_DIAG = {
    "junos": ["show ldp session", "show ldp neighbor", "show ldp interface", "show log messages | match LDP | last 30"],
    "nxos":  ["terminal length 0", "show mpls ldp neighbor", "show mpls ldp discovery", "show logging | include LDP | last 30"],
    "ios":   ["terminal length 0", "show mpls ldp neighbor", "show mpls ldp discovery", "show logging | include LDP"],
    "xr":    ["terminal length 0", "show mpls ldp neighbor brief", "show mpls ldp discovery", "show logging last 30"],
}
_BFD_DIAG = {
    "junos": ["show bfd session extensive", "show log messages | match bfd | last 30"],
    "nxos":  ["terminal length 0", "show bfd neighbors detail", "show logging | include BFD | last 30"],
    "ios":   ["terminal length 0", "show bfd neighbors details", "show logging | include BFD"],
    "xr":    ["terminal length 0", "show bfd session detail", "show logging last 30"],
}
_FLAP_BGP_DIAG = {
    "junos": ["show bgp summary", "show bgp neighbor", "show log messages | match BGP | last 30"],
    "nxos":  ["terminal length 0", "show bgp vrf all summary", "show logging | include BGP | last 30"],
    "ios":   ["terminal length 0", "show bgp summary", "show logging | include BGP"],
    "xr":    ["terminal length 0", "show bgp ipv4 unicast summary", "show logging last 30"],
}
_FLAP_OSPF_DIAG = {
    "junos": ["show ospf neighbor detail", "show log messages | match OSPF | last 30"],
    "nxos":  ["terminal length 0", "show ip ospf neighbor detail", "show logging | include OSPF | last 30"],
    "ios":   ["terminal length 0", "show ip ospf neighbor detail", "show logging | include OSPF"],
    "xr":    ["terminal length 0", "show ospf neighbor detail", "show logging last 30"],
}
_OSPF_MISS_DIAG = {
    "junos": ["show ospf interface", "show ospf neighbor", "show interfaces terse"],
    "nxos":  ["terminal length 0", "show ip ospf interface brief", "show ip ospf interface", "show ip ospf neighbor"],
    "ios":   ["terminal length 0", "show ip ospf interface brief", "show ip ospf interface", "show ip ospf neighbor"],
    "xr":    ["terminal length 0", "show ospf interface brief", "show ospf neighbor"],
}
_ROUTE_DIAG = {
    "junos": ["show route summary", "show route protocol ospf summary", "show route protocol bgp summary"],
    "nxos":  ["terminal length 0", "show ip route summary", "show ip ospf neighbor", "show bgp vrf all summary"],
    "ios":   ["terminal length 0", "show ip route summary", "show ip ospf neighbor", "show bgp summary"],
    "xr":    ["terminal length 0", "show route summary", "show ospf neighbor", "show bgp ipv4 unicast summary"],
}
_BLIND_DIAG = {
    "junos": ["show system uptime"], "nxos": ["show system uptime"],
    "ios": ["show version | include uptime"], "xr": ["show version | include uptime"],
}

DIAG_SETS = {
    T_ISIS: _ISIS_DIAG, T_LDP: _LDP_DIAG, T_BFD: _BFD_DIAG,
    T_BGPFLAP: _FLAP_BGP_DIAG, T_OSPFFLAP: _FLAP_OSPF_DIAG, T_OSPFMISS: _OSPF_MISS_DIAG,
    T_EXPECTED: _OSPF_MISS_DIAG, T_ROUTES: _ROUTE_DIAG, T_ROUTEMISS: _ROUTE_DIAG,
    T_BLIND: _BLIND_DIAG, T_BGPPFX: _FLAP_BGP_DIAG,
}


# ═════════════════════════════════════════════════════════════════════════════
# Neighbor evaluation (down / lost / never-up / flap)
# ═════════════════════════════════════════════════════════════════════════════
class Result:
    def __init__(self):
        self.problems: list = []
        self.iface = ""
        self.peer = ""

    def add(self, text: str, iface: str = "", peer: str = ""):
        self.problems.append(text)
        if not self.iface and iface:
            self.iface = iface
        if not self.peer and peer:
            self.peer = peer


def evaluate_neighbors(device: dict, proto: str, current: dict, expected=(),
                       report_down: bool = True, now: Optional[float] = None) -> Result:
    """Compare what the device reports now with what we remember.

    current  : {key: {up, state, iface, uptime, changes}}
    expected : neighbors that MUST exist (devices.yaml) — alerts even if never seen
    report_down : False for BGP/OSPF, whose down/lost logic lives in health.py
                  (only flap detection + memory are wanted from here)
    """
    now = _now() if now is None else now
    dev = memory.dev(device["id"])
    seen = dev["neighbors"].setdefault(proto, {})
    last_ts = dev["last_check"].get(proto)
    res = Result()
    label = PROTO_LABEL.get(proto, proto)
    new_flaps = []

    for key, info in current.items():
        rec = seen.setdefault(key, {"first_seen": now})
        if info["up"]:
            if rec.get("ever_up") and rec.get("up", True):
                reason = None
                if info.get("changes") is not None and rec.get("changes") is not None \
                        and info["changes"] > rec["changes"]:
                    reason = f"{info['changes'] - rec['changes']} state change(s) since the last check"
                elif info.get("uptime") is not None and last_ts and rec.get("last_seen_up") \
                        and info["uptime"] + SHORT_FLAP_SLACK < now - last_ts:
                    reason = (f"up for only {int(info['uptime'])}s although it was last checked "
                              f"{int(now - last_ts)}s ago")
                if reason:
                    new_flaps.append(f"{label} neighbor {key}"
                                     f"{' on ' + (info['iface'] or rec.get('iface', '')) if (info['iface'] or rec.get('iface')) else ''}"
                                     f" flapped — {reason}")
                    res.iface = res.iface or info["iface"] or rec.get("iface", "")
                    res.peer = res.peer or key
            if not rec.get("ever_up"):
                memory.touch()
            rec.update({"ever_up": True, "up": True, "last_seen": now, "last_seen_up": now,
                        "iface": info["iface"] or rec.get("iface", ""), "changes": info.get("changes")})
        else:
            rec["up"] = False
            rec["iface"] = info["iface"] or rec.get("iface", "")
            if report_down:
                never = "" if rec.get("ever_up") else " (never been up)"
                res.add(f"{label} neighbor {key} is {info['state']}{never}"
                        f"{' on ' + rec['iface'] if rec.get('iface') else ''}", rec.get("iface", ""), key)

    if report_down:
        for key, rec in seen.items():
            if key not in current and rec.get("ever_up"):
                rec["up"] = False
                res.add(f"{label} neighbor {key} is no longer present (adjacency lost)"
                        f"{' on ' + rec['iface'] if rec.get('iface') else ''}", rec.get("iface", ""), key)

    # Flap hold: keep the flap visible for FLAP_HOLD_SECONDS
    if new_flaps:
        dev["flap_until"][proto] = now + FLAP_HOLD_SECONDS
        dev["flap_text"][proto] = "; ".join(new_flaps)
    if now < dev["flap_until"].get(proto, 0):
        res.add(dev["flap_text"].get(proto, f"{label} flap detected"), res.iface, res.peer)

    dev["last_check"][proto] = now
    memory.touch()
    return res


def never_up_expected(device: dict, proto: str, current: dict, expected) -> list:
    """Expected neighbors that are not up and have never been seen up."""
    seen = memory.dev(device["id"])["neighbors"].setdefault(proto, {})
    out = []
    for key in expected or ():
        key = str(key).strip()
        if not key:
            continue
        info = current.get(key)
        if info and info["up"]:
            continue
        if seen.get(key, {}).get("ever_up"):
            continue                     # "lost" — the protocol's own check reports it
        state = info["state"] if info else "absent"
        out.append(f"expected {PROTO_LABEL.get(proto, proto)} neighbor {key} has never come up (currently {state})")
        seen.setdefault(key, {"first_seen": _now(), "expected": True})
    return out


# ═════════════════════════════════════════════════════════════════════════════
# Route table evaluation
# ═════════════════════════════════════════════════════════════════════════════
def route_deviation(base: Optional[dict], current: dict) -> tuple:
    """Pure comparison -> (problems[list[str]], severity). No state is changed."""
    if not base:
        return [], "P2"

    def outside(b, c):
        return abs(c - b) >= max(ROUTE_MIN_DELTA, b * ROUTE_TOLERANCE_PCT / 100.0)

    problems, severity = [], "P3"
    b_total, c_total = base["total"], current["total"]
    if outside(b_total, c_total):
        problems.append(f"total routes {'dropped' if c_total < b_total else 'grew'} from {b_total} to {c_total}")
        if c_total < b_total:
            severity = "P2"
    for proto, b in (base.get("by_proto") or {}).items():
        if b < 1:
            continue
        c = current["by_proto"].get(proto, 0)
        if c < b and outside(b, c):
            problems.append(f"{proto} routes dropped from {b} to {c}")
            severity = "P1" if c == 0 else ("P2" if severity != "P1" else severity)
    return problems, severity


def evaluate_routes(device: dict, current: dict) -> tuple:
    """-> (problem_text | None, severity). Learns a baseline, then compares."""
    r = memory.dev(device["id"])["routes"]
    r["last"] = current
    base = r.get("baseline")
    if not base:
        samples = r.setdefault("samples", [])
        samples.append(current["total"])
        del samples[:-ROUTE_LEARN_SAMPLES]
        if len(samples) >= ROUTE_LEARN_SAMPLES and max(samples) - min(samples) <= max(
                ROUTE_MIN_DELTA, max(samples) * ROUTE_TOLERANCE_PCT / 100):
            r["baseline"] = {"total": sorted(samples)[len(samples) // 2], "by_proto": dict(current["by_proto"])}
            r["samples"] = []
            memory.touch()
            print(f"[PROTO] {device['name']}: route baseline learned = {r['baseline']['total']}")
        return None, "P2"

    problems, severity = route_deviation(base, current)
    if problems:
        return "; ".join(problems), severity

    # within tolerance -> drift the baseline slowly so organic growth is not an alert
    base["total"] = int(round(base["total"] * 0.9 + current["total"] * 0.1))
    for proto, c in current["by_proto"].items():
        old = base.setdefault("by_proto", {}).get(proto)
        base["by_proto"][proto] = c if old is None else int(round(old * 0.9 + c * 0.1))
    memory.touch()
    return None, "P2"


# ═════════════════════════════════════════════════════════════════════════════
# Cycle: one device, one routing pass
# ═════════════════════════════════════════════════════════════════════════════
class Cycle:
    """
    raise_fn(device, alert_type, severity, description, interface="")
    clear_fn(device, alert_type)
    run_fn(device, command) -> str            (raises on SSH failure)
    """

    def __init__(self, device: dict, raise_fn, clear_fn, run_fn):
        self.device = device
        self.raise_fn, self.clear_fn, self.run_fn = raise_fn, clear_fn, run_fn
        self.osk = os_key(device)
        self.expected_problems: list = []
        self.failed_checks: list = []
        self._probe_ok: Optional[bool] = None

    # ── liveness probe: tells "no neighbors" apart from "cannot read the device" ──
    _PROBE = {"junos": "show system uptime", "srl": "show version"}

    def _cli_alive(self) -> bool:
        if self._probe_ok is None:
            try:
                out = self.run_fn(self.device, self._PROBE.get(self.osk, "show clock"))
                self._probe_ok = bool(out and out.strip()) and not looks_like_cli_error(out)
            except Exception:
                self._probe_ok = False
        return self._probe_ok

    # ── command runner with failure accounting ────────────────────────────
    def run(self, command: str, check: str) -> Optional[str]:
        """Returns the output; '' for a genuinely empty answer (e.g. no neighbors);
        None when the device could not be read (SSH failure / blind CLI / unsupported)."""
        import store
        dev_id = self.device["id"]
        now = _now()
        skip_until = store.get_health_state(dev_id, f"_unsupported:{check}", 0) or 0
        if now < skip_until:
            return None
        try:
            out = self.run_fn(self.device, command)
        except Exception as e:
            n = store.bump_counter(dev_id, f"_fail:{check}")
            print(f"[PROTO] {self.device['name']}: {check} failed ({e}) [{n}/{CHECK_FAIL_AFTER}]")
            if n >= CHECK_FAIL_AFTER:
                self.failed_checks.append(f"{check}: {str(e)[:120]}")
            return None
        if not out or not out.strip():
            # Many protocol commands print nothing when there are no neighbors, so
            # empty is only a failure if a trivial command ALSO returns nothing.
            if self._cli_alive():
                store.reset_counter(dev_id, f"_fail:{check}")
                return ""
            n = store.bump_counter(dev_id, f"_fail:{check}")
            print(f"[PROTO] {self.device['name']}: {check} returned nothing and the CLI probe failed [{n}/{CHECK_FAIL_AFTER}]")
            if n >= CHECK_FAIL_AFTER:
                self.failed_checks.append(f"{check}: device returned no output")
            return None
        if looks_like_cli_error(out):
            # Platform doesn't have this command (or protocol licence missing).
            # Not a monitoring failure — stop asking for a while.
            store.set_health_state(dev_id, f"_unsupported:{check}", now + UNSUPPORTED_RETRY_SECONDS)
            store.reset_counter(dev_id, f"_fail:{check}")
            print(f"[PROTO] {self.device['name']}: '{command}' not supported here — "
                  f"skipping {check} for {UNSUPPORTED_RETRY_SECONDS}s")
            return None
        store.reset_counter(dev_id, f"_fail:{check}")
        return out

    def _expected(self, proto: str) -> list:
        exp = self.device.get("expected_neighbors") or {}
        v = exp.get(proto) or []
        return [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]

    def _apply(self, alert_type: str, severity: str, res: Result, label: str):
        if res.problems:
            self.raise_fn(self.device, alert_type, severity,
                          f"{label}: " + "; ".join(res.problems) + f" on {self.device['name']}.",
                          interface=res.iface)
        else:
            self.clear_fn(self.device, alert_type)

    # ── BGP / OSPF feeds (output already fetched by health.py) ────────────
    def feed_bgp(self, output: str):
        try:
            cur = parse_bgp_peers(output, self.osk)
            res = evaluate_neighbors(self.device, "bgp", cur, report_down=False)
            self._apply(T_BGPFLAP, "P2", res, "BGP session flapped")
            self.expected_problems += never_up_expected(self.device, "bgp", cur, self._expected("bgp"))
        except Exception as e:
            print(f"[PROTO] BGP flap tracking failed on {self.device['name']}: {e}")
        try:
            pfx = evaluate_bgp_prefixes(self.device, parse_bgp_prefixes(output, self.osk))
            if pfx:
                self.raise_fn(self.device, T_BGPPFX, "P1",
                              f"BGP route loss on {self.device['name']}: " + "; ".join(pfx) +
                              ". The session looks healthy but traffic to those prefixes can be black-holed "
                              "(check the peer's export policy, a max-prefix limit or a route filter change).")
            else:
                self.clear_fn(self.device, T_BGPPFX)
        except Exception as e:
            print(f"[PROTO] BGP prefix tracking failed on {self.device['name']}: {e}")

    def feed_ospf_keys(self, current_states: dict):
        """current_states: {neighbor_id: state} from health._parse_ospf_neighbors."""
        cur = {k: {"up": s == "full", "state": s, "iface": "", "uptime": None, "changes": None}
               for k, s in current_states.items()}
        self.expected_problems += never_up_expected(self.device, "ospf", cur, self._expected("ospf"))

    # ── individual checks ────────────────────────────────────────────────
    def check_ospf_detail(self):
        cmd = CMDS["ospf_detail"].get(self.osk)
        if not cmd:
            return
        out = self.run(cmd, "ospf-detail")
        if out is None:
            return
        cur = parse_ospf_detail(out, self.osk)
        res = evaluate_neighbors(self.device, "ospf-flap", cur, report_down=False)
        self._apply(T_OSPFFLAP, "P2", res, "OSPF adjacency flapped")

    def check_ospf_interfaces(self):
        cmd = CMDS["ospf_iface"].get(self.osk)
        if not cmd:
            return
        out = self.run(cmd, "ospf-iface")
        if out is None:
            return
        bad = parse_ospf_iface_problems(out)
        if bad:
            self.raise_fn(self.device, T_OSPFMISS, "P2",
                          f"OSPF is enabled on {', '.join(bad)} on {self.device['name']} but no neighbor "
                          f"has formed on it (0/0 adjacencies).", interface=bad[0])
        else:
            self.clear_fn(self.device, T_OSPFMISS)

    def check_proto(self, proto: str, alert_type: str, parser, severity: str = "P2"):
        cmd = CMDS[proto].get(self.osk)
        if not cmd:
            return
        out = self.run(cmd, proto)
        if out is None:
            return
        cur = parser(out, self.osk)
        exp = self._expected(proto)
        res = evaluate_neighbors(self.device, proto, cur, expected=exp, report_down=True)
        res.problems += never_up_expected(self.device, proto, cur, exp)
        # never-up expected neighbors belong to this protocol's own alert
        self._apply(alert_type, severity, res, f"{PROTO_LABEL[proto]} problem")

    def check_routes(self):
        cmd = CMDS["route_summary"].get(self.osk)
        if cmd:
            out = self.run(cmd, "route-summary")
            if out is not None:
                cur = parse_route_summary(out, self.osk)
                if cur is None:
                    print(f"[PROTO] {self.device['name']}: could not read the route summary — route-count check idle")
                else:
                    text, sev = evaluate_routes(self.device, cur)
                    if text:
                        self.raise_fn(self.device, T_ROUTES, sev, f"Route table changed on {self.device['name']}: {text}.")
                    else:
                        self.clear_fn(self.device, T_ROUTES)
        wanted = (self.device.get("expected_routes") or [])[:MAX_EXPECTED_ROUTES]
        if wanted:
            missing = []
            for prefix in wanted:
                c = route_lookup_command(self.osk, str(prefix))
                if not c:
                    continue
                out = self.run(c, f"route:{prefix}")
                if out is None:
                    continue
                if route_missing(out, self.osk):
                    missing.append(str(prefix))
            if missing:
                self.raise_fn(self.device, T_ROUTEMISS, "P1",
                              f"Required route(s) missing from the routing table on {self.device['name']}: "
                              f"{', '.join(missing)}.")
            else:
                self.clear_fn(self.device, T_ROUTEMISS)

    def run_all(self):
        """Every extra protocol check. Each is isolated so one failing parser
        or command can never stop the others."""
        steps = (
            lambda: self.check_proto("isis", T_ISIS, parse_isis),
            lambda: self.check_proto("ldp", T_LDP, parse_ldp),
            lambda: self.check_proto("bfd", T_BFD, parse_bfd),
            self.check_ospf_detail,
            self.check_ospf_interfaces,
            self.check_routes,
        )
        for step in steps:
            try:
                step()
            except Exception as e:
                print(f"[PROTO] check error on {self.device['name']}: {e}")

    def finish(self):
        """Expected-but-never-up summary, silent-failure alert, save memory."""
        if self.expected_problems:
            self.raise_fn(self.device, T_EXPECTED, "P2",
                          f"On {self.device['name']}: " + "; ".join(self.expected_problems) + ".")
        else:
            self.clear_fn(self.device, T_EXPECTED)

        if self.failed_checks:
            self.raise_fn(self.device, T_BLIND, "P3",
                          f"Monitoring on {self.device['name']} is blind — {CHECK_FAIL_AFTER}+ checks in a row "
                          f"could not read the device: " + "; ".join(self.failed_checks[:4]) +
                          ". Protocol problems on this device will not be detected until this is fixed.")
        else:
            self.clear_fn(self.device, T_BLIND)
        memory.save()
