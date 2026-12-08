"""
Issue advice — plain-language explanation + suggested remediation for every
alert type the collectors raise. Works with no LLM and no device access, so
the Issues page always shows *what* is wrong and *how to bring it back to
normal*; the AI agent (if a GROQ_API_KEY is set) adds evidence on top.
"""
import re

_KB = {
    "link down": {
        "summary": "An interface changed state to down (or was administratively shut).",
        "impact": "Traffic on this link stops; anything routed over it fails over or is lost.",
        "causes": ["Interface shut down in config", "Cable / optic / remote port failure",
                   "Remote device rebooted or its port is down"],
        "steps": ["Check whether the interface is administratively down (config) or down/down (physical)",
                  "If admin-down: bring it up with the commands below",
                  "If down/down: check cable, optic (DOM levels) and the far-end port"],
        "commands": {"xr": ["show interfaces {iface}", "configure", "interface {iface}", "no shutdown", "commit"],
                     "ios": ["show interfaces {iface}", "configure terminal", "interface {iface}", "no shutdown", "end"],
                     "nxos": ["show interface {iface}", "configure terminal", "interface {iface}", "no shutdown"],
                     "junos": ["show interfaces {iface} terse", "configure", "delete interfaces {iface} disable", "commit"]},
    },
    "optical signal lost (los)": {
        "summary": "The optic is receiving no usable light — the fibre path is broken or disconnected.",
        "impact": "The link is down; everything routed over it fails over or is lost.",
        "causes": ["Fibre cut / damaged cable", "Patch cord unplugged, cracked or badly bent", "Far-end laser off or transceiver failed",
                   "Wrong or dirty connector"],
        "steps": ["Open Optical → OTDR and check the latest trace for a break and its distance from this device",
                  "Inspect and clean both connectors; swap the patch cord", "Swap the optic and try a known-good one",
                  "Check the far-end Tx power; if it is fine the fault is in the fibre path"],
        "commands": {"xr": ["show controllers optics {iface}"], "ios": ["show interfaces {iface} transceiver detail"],
                     "nxos": ["show interface {iface} transceiver details"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "optical rx power critical": {
        "summary": "Received light is far below normal — the link is close to failing.",
        "impact": "Errors and flaps are likely; the link may drop at any moment.",
        "causes": ["Dirty or damaged connector", "Tight bend / stressed fibre", "Ageing splice", "Failing far-end laser"],
        "steps": ["Clean and re-seat both connectors", "Run an OTDR test to find the lossy event", "Compare Rx with the optic's sensitivity range"],
        "commands": {"xr": ["show controllers optics {iface}"], "ios": ["show interfaces {iface} transceiver detail"],
                     "nxos": ["show interface {iface} transceiver details"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "optical rx power low": {
        "summary": "Received light is below the warning level.",
        "impact": "No outage yet, but the margin is shrinking.",
        "causes": ["Dirty connector", "Bend or pinch in the fibre", "Too many splices / patch panels on the path"],
        "steps": ["Clean the connectors", "Check the patch cord and bend radius", "Schedule an OTDR test"],
        "commands": {"xr": ["show controllers optics {iface}"], "ios": ["show interfaces {iface} transceiver detail"],
                     "nxos": ["show interface {iface} transceiver details"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "optical rx power high": {
        "summary": "The receiver is getting more light than it is designed for (overload).",
        "impact": "Bit errors or link flaps now; long-term damage to the receiver if left.",
        "causes": ["Long-reach optic on a short link", "Missing optical attenuator", "Wrong optic type fitted"],
        "steps": ["Fit an attenuator of the right value, or swap to a shorter-reach optic", "Re-check Rx power after the change"],
        "commands": {},
    },
    "optical tx laser off": {
        "summary": "Our own transmitter is not emitting light, so the far end sees no signal.",
        "impact": "The link is down or about to go down.",
        "causes": ["Port shut down / laser disabled in config", "Failed optic", "Optic not seated"],
        "steps": ["Check the port is enabled", "Reseat the optic", "Replace the optic if Tx stays dark"],
        "commands": {"xr": ["show controllers optics {iface}"], "ios": ["show interfaces {iface} transceiver"],
                     "nxos": ["show interface {iface} transceiver details"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "transceiver not reporting": {
        "summary": "An optic that used to report light levels no longer does.",
        "impact": "The link may be down, or monitoring of it has been lost.",
        "causes": ["Optic removed or not seated", "Failed transceiver module", "Port reconfigured"],
        "steps": ["Check the cage on site", "Reseat or replace the optic", "If it was removed on purpose, ignore/resolve this"],
        "commands": {"ios": ["show interfaces {iface} transceiver"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "bgp prefix loss": {
        "summary": "A BGP session is Established but the peer stopped sending (most of) its routes.",
        "impact": "Traffic to the missing prefixes is black-holed or takes a worse path while the session looks healthy.",
        "causes": ["Peer changed its export policy / route filter", "Max-prefix or prefix-limit reached", "Upstream lost its own routes", "Local import policy change"],
        "steps": ["Compare received routes with what the peer should send", "Check policy/filter changes on both sides",
                  "Check the peer's advertised routes and any max-prefix log message"],
        "commands": {"ios": ["show bgp summary", "show bgp neighbors {peer} received-routes"],
                     "xr": ["show bgp ipv4 unicast summary", "show bgp neighbors {peer}"],
                     "nxos": ["show bgp vrf all summary", "show bgp ipv4 unicast neighbors {peer}"],
                     "junos": ["show bgp summary", "show route receive-protocol bgp {peer}"]},
    },
    "optical tx power low": {
        "summary": "The transceiver is transmitting weakly — the laser is ageing or failing.",
        "impact": "The far end sees low light; errors and link loss follow.",
        "causes": ["Transceiver laser end-of-life", "Overheating optic", "Unsupported / faulty optic"],
        "steps": ["Replace the transceiver", "Check port cooling and the optic temperature"],
        "commands": {"xr": ["show controllers optics {iface}"], "ios": ["show interfaces {iface} transceiver detail"],
                     "nxos": ["show interface {iface} transceiver details"], "junos": ["show interfaces diagnostics optics {iface}"]},
    },
    "optical power degrading": {
        "summary": "Received light dropped suddenly compared with the recent level.",
        "impact": "An early warning — something changed on the fibre path.",
        "causes": ["Connector got dirty or loose", "Someone moved / bent the cable", "Fibre under stress"],
        "steps": ["Check whether anyone worked at the rack or patch panel", "Clean and re-seat the connectors", "Run an OTDR test"],
        "commands": {},
    },
    "transceiver temperature high": {
        "summary": "The optic is running hot.",
        "impact": "Hot optics age quickly and can fail or raise errors.",
        "causes": ["Blocked airflow / failed fan", "High room temperature", "Faulty transceiver"],
        "steps": ["Check chassis fans and airflow", "Check room temperature", "Replace the optic if it stays hot"],
        "commands": {"xr": ["show environment temperatures"], "ios": ["show environment temperature"],
                     "nxos": ["show environment temperature"], "junos": ["show chassis environment"]},
    },
    "link flapping": {
        "summary": "The interface keeps going up and down.",
        "impact": "Routing protocols reconverge repeatedly; traffic is intermittently lost.",
        "causes": ["Damaged or dirty fibre connector", "Marginal optical power", "Failing optic or cable", "Duplex / speed mismatch"],
        "steps": ["Check Rx/Tx power on the Optical tab", "Clean/replace the patch cord and optic", "Run an OTDR test on the link"],
        "commands": {"xr": ["show interfaces {iface}", "show controllers optics {iface}"], "ios": ["show interfaces {iface}"],
                     "nxos": ["show interface {iface}"], "junos": ["show interfaces {iface} extensive"]},
    },
    "fibre cut (otdr)": {
        "summary": "An OTDR test found a break in the fibre.",
        "impact": "The link is (or will be) down until the fibre is repaired.",
        "causes": ["Cable cut by construction / rodents", "Broken splice or connector", "Fibre pulled loose"],
        "steps": ["Note the break distance in the alert and find it on the cable route map", "Dispatch a crew with the distance",
                  "Re-test with the OTDR after repair and confirm it passes", "Traffic should already be on a backup path — verify it"],
        "commands": {},
    },
    "fibre fault (otdr)": {
        "summary": "An OTDR test found a serious loss or reflection on the fibre.",
        "impact": "High risk of errors or link loss.",
        "causes": ["Bad splice", "Damaged / dirty connector", "Sharp bend or crush point"],
        "steps": ["Inspect and clean or re-splice at the reported distance", "Re-test after the repair"],
        "commands": {},
    },
    "fibre degradation (otdr)": {
        "summary": "An OTDR test shows more loss than the reference trace.",
        "impact": "Reduced optical margin — not an outage yet.",
        "causes": ["Ageing splices", "New bend or stress on the cable"],
        "steps": ["Compare with the reference trace", "Schedule maintenance at the reported distances"],
        "commands": {},
    },
    "device unreachable": {
        "summary": "The device does not answer ICMP from the monitoring server.",
        "impact": "The device is treated as down; nothing behind it can be monitored.",
        "causes": ["Device powered off / crashed", "Management path or ACL broken",
                   "Wrong IP in the device record", "Monitoring server lost its own network"],
        "steps": ["Confirm the IP in Devices → Edit is correct",
                  "Ping the device from another host to rule out a monitoring-server issue",
                  "Check power / console / upstream link"],
        "commands": {},
    },
    "ssh unreachable": {
        "summary": "The device answers ping but an SSH session could not be opened.",
        "impact": "CLI-based checks and auto-remediation cannot run.",
        "causes": ["Wrong username/password/port saved for the device", "SSH not enabled / crypto key missing",
                   "VTY ACL or max sessions reached"],
        "steps": ["Open Devices → Edit and verify username, password and SSH port",
                  "Log in manually to confirm the credentials work",
                  "On the device confirm SSH is enabled and VTY lines allow this server"],
        "commands": {"xr": ["show ssh session details", "show run ssh"],
                     "ios": ["show ip ssh", "show line vty 0 4"], "nxos": ["show ssh server"], "junos": ["show system connections | match 22"]},
    },
    "ssh unavailable": {
        "summary": "SSH is down but SNMP still answers, so monitoring continues in a reduced mode.",
        "impact": "Health checks and auto-fix are limited until SSH is restored.",
        "causes": ["SSH disabled or misconfigured", "Credentials changed on the device"],
        "steps": ["Verify SSH settings/credentials in Devices → Edit", "Restore SSH on the device"],
        "commands": {},
    },
    "high cpu utilization": {
        "summary": "CPU stayed above the configured threshold.",
        "impact": "Control-plane instability, slow CLI, possible protocol flaps.",
        "causes": ["Routing churn / flapping neighbor", "Heavy logging or debug enabled", "Traffic punted to CPU"],
        "steps": ["Find the top process", "Disable any debug", "Look for a flapping link/neighbor causing churn"],
        "commands": {"xr": ["show processes cpu | exclude 0%", "undebug all"], "ios": ["show processes cpu sorted | exclude 0.00", "undebug all"],
                     "nxos": ["show processes cpu sort", "undebug all"], "junos": ["show system processes extensive"]},
    },
    "high memory utilization": {
        "summary": "Memory usage stayed above the configured threshold.",
        "impact": "Risk of process restarts or device instability if it keeps growing.",
        "causes": ["Large routing table", "Memory leak", "Too many sessions/logs"],
        "steps": ["Identify the biggest consumer", "Check for a leak (does it keep growing?)", "Plan a maintenance window if needed"],
        "commands": {"xr": ["show memory summary", "show processes memory"], "ios": ["show processes memory sorted"],
                     "nxos": ["show system resources"], "junos": ["show system memory"]},
    },
    "high bandwidth utilization": {
        "summary": "An interface is close to its link capacity.",
        "impact": "Queue drops, latency and packet loss for traffic on that link.",
        "causes": ["Traffic growth / backup jobs", "Rerouted traffic after a failure elsewhere", "Undersized link"],
        "steps": ["Identify top talkers", "Check whether a parallel path is down", "Consider QoS or adding capacity"],
        "commands": {"xr": ["show interfaces | include rate|line protocol"], "ios": ["show interfaces | include rate|line protocol"],
                     "nxos": ["show interface counters"], "junos": ["monitor interface traffic"]},
    },
    "interface errors": {
        "summary": "CRC / input / output error counters are increasing on an interface.",
        "impact": "Retransmissions and slow or unreliable traffic on that link.",
        "causes": ["Bad cable or dirty/failing optic", "Speed/duplex mismatch", "Faulty port at either end"],
        "steps": ["Clear counters and see if they climb again", "Check optic light levels", "Swap cable/optic, compare both ends"],
        "commands": {"xr": ["show interfaces {iface}", "clear counters interface {iface}"],
                     "ios": ["show interfaces {iface}", "clear counters {iface}"],
                     "nxos": ["show interface {iface} counters errors", "clear counters interface {iface}"],
                     "junos": ["show interfaces {iface} extensive", "clear interfaces statistics {iface}"]},
    },
    "bgp session down": {
        "summary": "A BGP neighbor is not in the Established state.",
        "impact": "Routes from that peer are withdrawn; traffic may be blackholed or rerouted.",
        "causes": ["Peer unreachable / link down", "Hold-timer expiry", "AS or authentication mismatch", "Prefix limit exceeded"],
        "steps": ["Check reachability to the peer", "Read the neighbor's last-reset reason", "Fix the cause, then soft-reset the session"],
        "commands": {"xr": ["show bgp summary", "show bgp neighbors {peer}", "clear bgp {peer} soft"],
                     "ios": ["show ip bgp summary", "show ip bgp neighbors {peer}", "clear ip bgp {peer} soft"],
                     "nxos": ["show bgp sessions", "clear ip bgp {peer}"], "junos": ["show bgp summary", "clear bgp neighbor {peer} soft"]},
    },
    "ospf neighbor flap": {
        "summary": "An OSPF neighbor is not in FULL state or keeps changing state.",
        "impact": "Routing reconvergence and short traffic loss.",
        "causes": ["Unstable link", "MTU or timer mismatch", "Authentication mismatch"],
        "steps": ["Check neighbor state and the adjacency-change logs", "Compare MTU/hello/dead on both ends", "Fix the underlying link"],
        "commands": {"xr": ["show ospf neighbor", "show ospf interface"], "ios": ["show ip ospf neighbor", "show ip ospf interface"],
                     "nxos": ["show ip ospf neighbors"], "junos": ["show ospf neighbor"],
                     "srl": ["show network-instance default protocols ospf neighbor"]},
    },
    "lldp neighbor lost": {
        "summary": "A device that was visible through LLDP is no longer seen on a link.",
        "impact": "The link or the far-end device may be down; topology and correlation lose that adjacency.",
        "causes": ["Link or port down / cable pulled", "Far-end device rebooting or LLDP disabled", "Optic or transceiver fault"],
        "steps": ["Check the local interface state and last flap time", "Check the far-end device is up and LLDP is enabled",
                  "Inspect the cable / optic if the interface is down"],
        "commands": {"xr": ["show lldp neighbors detail", "show interfaces brief"], "ios": ["show lldp neighbors detail", "show ip interface brief"],
                     "nxos": ["show lldp neighbors detail", "show interface status"], "junos": ["show lldp neighbors", "show interfaces terse"],
                     "srl": ["show system lldp neighbor", "show interface brief"]},
    },
    "is-is adjacency down": {
        "summary": "An IS-IS adjacency is down, stuck in Init, or has disappeared.",
        "impact": "Routes learned over that adjacency are withdrawn; traffic reconverges or is lost.",
        "causes": ["Link or port down / flapping", "Level, area, authentication or MTU mismatch", "Hello/hold timer mismatch",
                   "Neighbor reloaded or IS-IS process stopped", "Never configured on the far side (adjacency never formed)"],
        "steps": ["Check the interface and the adjacency state (Init = one-way hello)", "Compare level, area, auth, MTU and timers on both ends",
                  "Read the adjacency-change log for the reason", "Reset the adjacency only after the cause is fixed"],
        "commands": {"xr": ["show isis neighbors", "show isis interface", "show logging last 30"],
                     "ios": ["show clns neighbors", "show clns interface", "clear clns neighbors"],
                     "nxos": ["show isis adjacency", "show isis interface", "clear isis adjacency *"],
                     "junos": ["show isis adjacency", "show isis interface", "clear isis adjacency"]},
    },
    "ldp session down": {
        "summary": "An MPLS LDP session is not Operational or has disappeared.",
        "impact": "Label-switched paths over that session break: L3VPN / pseudowire traffic is dropped or falls back.",
        "causes": ["IGP route to the peer's LDP router-id lost", "Link down / flapping", "TCP 646 blocked by an ACL",
                   "Label-protocol, password or transport-address mismatch", "Peer reloaded"],
        "steps": ["Confirm the peer's loopback is reachable in the IGP", "Check the discovery (hello) adjacency", "Check ACLs for UDP/TCP 646",
                  "Compare transport address / password on both ends", "Reset the session once the cause is fixed"],
        "commands": {"xr": ["show mpls ldp neighbor brief", "show mpls ldp discovery", "clear mpls ldp neighbor {peer}"],
                     "ios": ["show mpls ldp neighbor", "show mpls ldp discovery", "clear mpls ldp neighbor {peer}"],
                     "nxos": ["show mpls ldp neighbor", "show mpls ldp discovery"],
                     "junos": ["show ldp session", "show ldp neighbor", "clear ldp session {peer}"]},
    },
    "bfd session down": {
        "summary": "A BFD session is Down / Init / AdminDown or has disappeared.",
        "impact": "The protocols that depend on BFD (BGP, OSPF, IS-IS, static routes) are torn down at once — fast failover or an outage.",
        "causes": ["Link or path failure", "Packet loss / congestion delaying BFD packets", "High CPU on either device",
                   "Timer too aggressive for the path", "BFD not enabled on the far side"],
        "steps": ["Check the underlying interface and path first (BFD only reports it)", "Check CPU and control-plane policing drops",
                  "Compare BFD intervals/multiplier on both ends", "Confirm BFD is enabled on both ends and for the right protocol"],
        "commands": {"xr": ["show bfd session detail", "show processes cpu | head 20"], "ios": ["show bfd neighbors details", "show processes cpu sorted | head 20"],
                     "nxos": ["show bfd neighbors detail"], "junos": ["show bfd session extensive"]},
    },
    "bgp session flap": {
        "summary": "A BGP session went down and came back between two checks (detected from the session's up-time / flap counter).",
        "impact": "Routes were withdrawn and re-advertised: a brief outage and a reconvergence burst.",
        "causes": ["Unstable link or optic", "Hold-timer expiry from CPU or congestion", "Peer reloaded or crashed", "Max-prefix or policy reset"],
        "steps": ["Read the neighbor's last-reset reason", "Check the link for errors/flaps at the same time", "Check CPU and control-plane drops on both ends"],
        "commands": {"xr": ["show bgp neighbors {peer}", "show logging last 30"], "ios": ["show ip bgp neighbors {peer}", "show logging | include BGP"],
                     "nxos": ["show bgp sessions", "show logging | include BGP"], "junos": ["show bgp neighbor {peer}", "show log messages | match BGP | last 30"]},
    },
    "ospf adjacency flap": {
        "summary": "An OSPF adjacency dropped and re-formed between two checks (detected from its up-time / state-change counter).",
        "impact": "Routing reconverged: short packet loss and SPF load.",
        "causes": ["Unstable link or optic", "MTU or timer mismatch that comes and goes", "Neighbor CPU overload", "Authentication re-key"],
        "steps": ["Check the interface error/flap history", "Read the adjacency-change log for the reason", "Compare MTU and hello/dead on both ends"],
        "commands": {"xr": ["show ospf neighbor detail", "show logging last 30"], "ios": ["show ip ospf neighbor detail", "show logging | include OSPF"],
                     "nxos": ["show ip ospf neighbor detail"], "junos": ["show ospf neighbor detail"]},
    },
    "ospf adjacency missing": {
        "summary": "OSPF is enabled on an interface that is up, but no neighbor has formed on it.",
        "impact": "No routes are exchanged over this link; the network is split or running on a longer path.",
        "causes": ["Far side not configured for OSPF", "Area, network-type, hello/dead timer or MTU mismatch", "Authentication mismatch",
                   "Passive-interface set by mistake", "ACL blocking OSPF (protocol 89)"],
        "steps": ["Compare area, network type, timers, MTU and auth with the far end", "Make sure the interface is not passive",
                  "Check ACLs / control-plane policy for OSPF"],
        "commands": {"xr": ["show ospf interface brief", "show ospf neighbor"], "ios": ["show ip ospf interface brief", "show ip ospf interface"],
                     "nxos": ["show ip ospf interface brief"], "junos": ["show ospf interface", "show ospf neighbor"]},
    },
    "expected neighbor missing": {
        "summary": "A neighbor listed as expected for this device has never come up.",
        "impact": "A session or adjacency you rely on does not exist, so the redundancy or path it provides is not there.",
        "causes": ["Not configured on one side", "Mismatched addressing / AS / area / level", "Link not connected or interface shut", "Peer device not yet deployed"],
        "steps": ["Confirm the neighbor id is right (Devices -> expected neighbors)", "Check the interface and reachability to the peer",
                  "Compare the protocol parameters on both ends", "If it was removed on purpose, remove it from the expected list"],
        "commands": {},
    },
    "route table change": {
        "summary": "The number of routes (total or from one protocol) moved outside its learned normal.",
        "impact": "A drop means prefixes were withdrawn (an upstream session or link failed); growth can mean a route leak.",
        "causes": ["A BGP/OSPF/IS-IS session or link went down", "Policy or filter change", "Route leak / redistribution loop", "Planned change"],
        "steps": ["Look for open session/link alerts on this device and its neighbors", "Check which protocol's count moved",
                  "If the change is intended, accept the new baseline (POST /api/protocols/<device>/routes/accept)"],
        "commands": {"xr": ["show route summary"], "ios": ["show ip route summary"], "nxos": ["show ip route summary"], "junos": ["show route summary"]},
    },
    "route missing": {
        "summary": "A route that must be in the routing table is not there.",
        "impact": "Traffic to that prefix is dropped or takes the wrong path.",
        "causes": ["The session or adjacency that carries it is down", "Upstream withdrew it", "Filter / policy change", "Next hop unreachable"],
        "steps": ["Find the protocol that should deliver the route", "Check that session and the next hop", "Review recent policy changes"],
        "commands": {},
    },
    "monitoring check failed": {
        "summary": "The device answers ping but its CLI could not be read several checks in a row, so protocol monitoring is blind.",
        "impact": "BGP/OSPF/IS-IS/LDP/BFD/route problems on this device will NOT be detected until this is fixed.",
        "causes": ["SSH session limit reached or VTY ACL", "Credentials changed", "AAA / privilege level blocks the show commands",
                   "Device CPU too busy to answer", "Command not available on this software"],
        "steps": ["Log in manually with the saved credentials", "Check VTY lines / max sessions and any ACL", "Check AAA authorization for show commands",
                  "Run Diagnose: it reconnects and proves a command works"],
        "commands": {},
    },
    "packet loss": {
        "summary": "Ping probes to the device are being dropped above the threshold.",
        "impact": "Applications see retransmits and slowness.",
        "causes": ["Congested or erroring link on the path", "Device CPU overload", "ICMP rate-limiting"],
        "steps": ["Run a traceroute to find where loss starts", "Check interface errors/utilization on the path"],
        "commands": {},
    },
    "high latency": {
        "summary": "Average round-trip time to the device is above the threshold.",
        "impact": "Slow applications, possible timeouts.",
        "causes": ["Congestion on the path", "Suboptimal routing", "Device CPU overload"],
        "steps": ["Traceroute to see which hop adds latency", "Check link utilization along the path"],
        "commands": {},
    },
    "environmental alarm": {
        "summary": "Temperature, fan or power-supply fault reported by the device.",
        "impact": "Hardware may shut down if the condition continues.",
        "causes": ["Failed fan / PSU", "Blocked airflow or high room temperature"],
        "steps": ["Check the environment output", "Inspect fans, PSUs and airflow on site", "Raise a hardware replacement if a part failed"],
        "commands": {"xr": ["show environment"], "ios": ["show environment all"], "nxos": ["show environment"], "junos": ["show chassis environment"]},
    },
}
_ALIASES = {"is-is adjacency down": "is-is adjacency down", "isis adjacency down": "is-is adjacency down",
            "ospf flap": "ospf neighbor flap", "bgp session drop": "bgp session down",
            "high packet loss": "packet loss", "interface error spike": "interface errors",
            "high error rate": "interface errors", "gnmi telemetry unavailable": "ssh unavailable"}

_GENERIC = {
    "summary": "A monitored condition crossed its alert threshold.",
    "impact": "Depends on the affected device or service.",
    "causes": ["See the alert description and the device logs"],
    "steps": ["Run Diagnose to collect CLI evidence", "Fix the underlying cause, then Resolve"],
    "commands": {},
}


def _family(device: dict | None) -> str:
    dt = ((device or {}).get("device_type") or "").lower()
    if "xr" in dt:
        return "xr"
    if "nxos" in dt:
        return "nxos"
    if "junos" in dt or "juniper" in dt:
        return "junos"
    if "nokia" in dt or "srl" in dt:
        return "srl"
    return "ios"


def _kb_for(alert_type: str) -> dict:
    key = (alert_type or "").lower().split(":")[0].strip()
    key = _ALIASES.get(key, key)
    return _KB.get(key, _GENERIC)


def describe(alert: dict, device: dict | None = None) -> dict:
    kb = _kb_for(alert.get("type"))
    desc = alert.get("description", "")
    iface = alert.get("interface") or ""
    if not iface:
        m = re.search(r"interface\s+(\S+)", desc, re.IGNORECASE)
        iface = m.group(1).rstrip(".,") if m else "<interface>"
    m = re.search(r"neighbor\s+(\d+\.\d+\.\d+\.\d+)", desc, re.IGNORECASE)
    peer = m.group(1) if m else "<peer-ip>"
    cmds = [c.format(iface=iface, peer=peer) for c in kb["commands"].get(_family(device), [])]
    return {"summary": kb["summary"], "impact": kb["impact"], "causes": kb["causes"],
            "steps": kb["steps"], "commands": cmds}


def offline_report(device: dict, alert: dict) -> str:
    """Markdown in the same section layout the AI produces, used when no LLM
    key is configured, so Diagnose still yields a usable RCA + fix."""
    a = describe(alert, device)
    causes = "\n".join(f"- {c}" for c in a["causes"])
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(a["steps"], 1))
    fix = (f"```\n" + "\n".join(a["commands"]) + "\n```") if a["commands"] else \
        "No CLI remediation applicable — this needs the manual steps above."
    return f"""## 🔍 TRIAGE
[{alert.get('severity')}] {alert.get('type')} on {device.get('name')} ({device.get('ip')}). {alert.get('description', '')}

## 🧠 ANALYSIS
{a['summary']}

Likely causes:
{causes}

## 🎯 ROOT CAUSE
**Root Cause:** {a['summary']}
**Confidence:** 60%
**Evidence:** rule-based analysis (no AI key configured) from the alert details.

## 🔧 REMEDIATION
{steps}

{fix}

## ⚠️ IMPACT & RISK
{a['impact']}

_Offline analysis — set GROQ_API_KEY in backend/.env to enable AI analysis of live CLI output._
"""
