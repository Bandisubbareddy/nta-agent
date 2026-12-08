# 2026-11-23 (7) — team confidentiality, self-service password change, Overview time range
- **Each team sees only its own issues.** New `services/access.py`. A login whose username is a team member's e-mail
  (Admin → Team members → create login) is linked to that member's team (Settings → Users role). Such a login only gets
  tickets / alarms / incidents / diagnosis sessions / mail history / notification log / health counters / live (SSE)
  events of its own team. Another team's ticket or alarm id answers **404** on every endpoint (read, edit, resolve, ack,
  mail, diagnose) so ids cannot be probed. Admin logins and Manager / Admin team members see everything; an operator that is
  not linked to a team sees nothing (deny by default); an unlinked read-only viewer sees all (`TEAM_SCOPE_VIEWERS=true` to hide).
  The team is decided by the same rule that picks who is e-mailed (`ownership.ticket_domain`).
  Device list / inventory / topology / interface state stay visible to every signed-in user (they hold no ticket content).
- Admin-only now (they act across all teams): Merge duplicates, Assign unassigned, Owner review + owner e-mails,
  manual alert injection, test notification, optical simulate. Their buttons are hidden for team members.
- **Live updates are filtered per browser** (`app.py` `broadcast()`), and a stream is re-opened every `SSE_MAX_AGE_SECONDS`
  (default 600) so a disabled login or a team change cannot keep an old stream alive.
- **Change password for everyone**: key icon in the top bar (all roles, not only the Admin tab). Current + new + repeat,
  show/hide, other browsers are signed out. Server: wrong "current password" guesses count towards the login lock-out
  (429), new password must differ from the current one, not equal the username / e-mail name, not a very common password.
- `/api/auth/me` and login now also return `team` (null = all teams); the top bar shows "<Team> team" for scoped users.
- **Overview "Issues raised" chart** now counts every ticket raised in the chosen range, including ones already resolved
  (before, resolved tickets were hidden so the chart only showed what was still open). Auto-refresh was already working.
- Build: `package-lock.json` was out of sync so `npm ci` (used by the Dockerfile) failed — lock regenerated, `typescript@4.9.5`
  pinned. Frontend rebuilt (`main.19e959d8.js`).
- Tests: new `tests_team_scope.py` (16 checks); `run_tests.py` runs it. `tests_dedupe.py` now identifies its test client.

# Fix: 401 on every API call, SSE reconnect storm, Influx stalls (latest)

* **Frontend sent no credentials.** `utils/api.js` had no login / token handling although the backend
  (`auth.py`) requires `Authorization: Bearer ...` on every `/api/*` call. Added `login`, `getMe`,
  `setToken`/`clearToken`, bearer header on every request (incl. diagnostic/chat streams and
  `MetricsChart`), and a 401 handler that signs the user out via the `nta-auth-expired` event.
  `AuthGate.jsx`, `AdminPanel.jsx` already imported these names - they now exist.
* **`hooks/useSSE.js`** now fetches a 60 s ticket (`POST /api/auth/sse-ticket`) before every connect and opens
  `/api/events?ticket=...`; reconnect backs off 2 s -> 30 s and stops when signed out
  (before: unauthenticated EventSource retried every 2 s -> endless `GET /api/events 401`).
* **InfluxDB down** no longer slows the poll cycle: client timeout (`INFLUX_TIMEOUT_MS`, default 2000) and a
  cooldown after a failed write (`INFLUX_COOLDOWN_SECONDS`, default 60) in `services/pipeline.py` and
  `services/influx_writer.py`. This was a main cause of "maximum number of running instances reached".
* **OSPF config feature repaired**: `routes/ospf.py` was never registered and its imports did not exist.
  Registered in `app.py`; added `os_family()` / `get_ospf_neighbor_command()` to `services/ssh.py` and
  `add_audit()/get_audit()/get_audit_entry()` (persisted to `instance/ospf_audit.json`) to `store.py`;
  API helpers `getOspfStatus/previewOspf/applyOspf/rollbackOspf/getOspfAudit` in `api.js`.
  (`OspfPanel.jsx` is still not mounted anywhere in `App.jsx`.)
* Added `GET /api/tickets/<id>/metrics` (used by `MetricsChart.jsx`).
* `index.html` is served with `Cache-Control: no-store`, and the server prints `[UI] Serving ... -> main.<hash>.js` at startup.
* Frontend `build/` regenerated (`main.84f08b28.js`).

# Update: alert policy (no more noise from non-real devices) + production wiring

**Alert policy** - `services/alert_policy.py`
- "*Session Down*" (BGP / LDP / BFD ...), "Optical Tx Laser Off", "SSH Unreachable" (+ "SSH Unavailable (monitored via SNMP)")
  and "Monitoring Check Failed" can no longer create an alarm, incident, ticket, e-mail, Teams post or SMS.
  The check sits in `correlation.raise_alert()` - the one place every collector goes through - and again at the top of each
  collector (poller, health/routing, optical, SNMP trap, syslog), so there is no back door and no wasted work.
- Rules are shell wildcards, editable live in Settings (`suppressed_alert_types`) or via `SUPPRESSED_ALERT_TYPES`.
  `simulated: true` on a device in devices.yaml additionally drops optical / reachability / session alerts for that device only.
  `ALLOWED_ALERT_TYPES` overrides; `ALERT_POLICY_ENABLED=false` switches it off.
- On start-up (and when the rules change) open tickets of a suppressed type left over from earlier runs are closed with a note.
  A ticket that also holds a real, live alarm is kept. Users, devices and settings are never touched.
- `GET /api/alert-policy` shows the rules and what was dropped; `POST /api/alert-policy/purge` re-runs the cleanup.
- Tests: `python tests_alert_policy.py` (13 checks). The detection suites run with the policy off so they keep testing detection.

**Production wiring that was missing from `app.py`** (the modules existed but were never connected, so the API was open)
- Login / roles / audit log (`auth.py`), security headers + JSON errors + `/api/healthz` `/api/readyz` (`hardening.py`).
- `AuthUser` / `AuditLog` models were missing from `models.py` (your database already had the tables - existing rows are untouched).
- CLI box restricted to read-only commands; Apply Fix refuses reload / erase / user changes.
- Router passwords encrypted in devices.yaml (`enc:v1:`), file mode 0600, atomic writes. Existing plain-text entries keep working
  and are encrypted the next time that device is saved.
- Random `SECRET_KEY` generated into `DATA_DIR/secret_key` instead of the guessable `dev-secret`; 2 MB request cap; CORS off unless
  `CORS_ORIGINS` is set; live-stream cap + bounded queues; rotating log file (`LOG_DIR`); scheduled backups; proxy headers (`TRUST_PROXY`).

---

# Update: BGP route loss, full down-peer list, optical fault causes

**Routing**
- `BGP Prefix Loss` (P1): an Established BGP peer that suddenly sends 0 prefixes, or loses >= `BGP_PREFIX_DROP_PCT` (50 %). Previously an Established session with no routes looked healthy. Peers that never sent prefixes are not flagged.
- `BGP Session Down` now names **every** down peer (it named only the first). Peers shut down on purpose (`Idle (Admin)` / Shutdown) are no longer raised as P1.
- Prefix counts parsed for IOS / XR / NX-OS / EOS (incl. PfxAcc column) and Junos.

**Optical**
- `Optical Rx Power High` (overload), `Optical Tx Laser Off` (P1, dead laser - was reported as "weak"), `Transceiver Not Reporting` (optic removed / module failed).
- Old readings are flagged **stale** in the UI instead of showing the last good value forever.
- Multi-lane optics (QSFP/CFP): the worst lane is used (a dead lane was hidden by the last healthy one).
- **Probable cause** (`GET /api/optical/<device_id>/diagnose?iface=...`, "Why?" button in the Optical tab): combines local + far-end light, link state, flaps and the latest OTDR trace into one verdict (fibre cut / far-end laser off / dirty connector / overload / ...). The same cause is written into LOS / Rx Low ticket text.

**Other:** `FLASK_SECRET_KEY` from .env was ignored (app only read `SECRET_KEY`) - fixed.
Tests: `python tests_routing_optical.py` (22 checks).

---

# Update: blind spots closed, auto-fix for every new alert, copy buttons fixed

**New checks** (`services/protocols.py`, run in the 10 s routing loop, devices in parallel)
- IS-IS adjacency, MPLS/LDP session, BFD session -> alerts `IS-IS Adjacency Down`, `LDP Session Down`, `BFD Session Down`.
- Route table: total + per-protocol route count against a learned baseline (`Route Table Change`), plus optional
  required routes in devices.yaml (`Route Missing`).
- OSPF interface that is up but has no neighbor (`OSPF Adjacency Missing`).
- **Never-been-up neighbors:** neighbor memory is saved to `backend/instance/protocol_memory.json` (survives restart);
  devices.yaml may list `expected_neighbors` / `expected_routes`; an expected neighbor that is not up alerts even if it
  was never seen working. API: `/api/protocols/<device>` (see routes/protocols.py), "learn" locks in what works now.
- **Very short flaps without syslog:** detected from the device's own up-time / state-change / flap counters
  (`BGP Session Flap`, `OSPF Adjacency Flap`, and flaps of IS-IS/LDP). Held 120 s (`FLAP_HOLD_SECONDS`) so it is not raised+cleared at once.
  Syslog patterns added for IS-IS / LDP / BFD for instant tickets.
- **Unreachable / silent devices:** SSH failing or no output N (3) checks in a row -> `Monitoring Check Failed` ticket.
  A trivial `show clock` probe separates "no neighbors" (normal) from "device unreadable". Commands the platform lacks are
  not failures and are not re-sent for an hour.

**Diagnose now fixes them** (`services/diagnostics.py`): IS-IS / LDP / BFD (re-read state -> session reset -> verify ->
interface bounce as last step, `AUTO_BOUNCE_INTERFACE=0` disables), Monitoring Check Failed (reconnect SSH and prove a command works),
Route changes (re-measure, say exactly what moved). Verification now parses the table instead of keyword-matching.

**Existing bugs fixed along the way**
- BGP check ran `terminal length 0` instead of the BGP summary on IOS/XR/NX-OS -> BGP was never actually checked there.
- Junos: `Establ` and the `inet.0:` line were read as a down BGP peer; OSPF "interface" was the dead-timer column.
- BGP/OSPF "verification" after a fix returned success almost regardless; a down BGP peer was soft-cleared (does nothing) instead of reset.
- OSPF neighbor memory was lost on restart; a fully vanished neighbor could not be remediated (no row to read).
- `copy running-config startup-config` could hang on the filename prompt -> new `ssh.save_config()`.
- A hung device delayed the 10 s check for every device -> devices now checked in parallel; down devices skipped.

**Copy buttons:** `navigator.clipboard` does not exist on plain `http://<ip>:5000` pages, so every Copy did nothing.
New `utils/clipboard.js` (execCommand fallback) used everywhere; Copy added to the Fix blocks (Agent drawer, Ticket). Frontend rebuilt.

Tests: `python tests_protocols.py` (31 checks), plus the two existing test files.


## Removed alarms / security tab (latest)
- "Optical Tx Laser Off" alarm + ticket no longer raised (services/optical.py). Old open ones auto-resolve.
- "SSH Unreachable" alarm + ticket no longer raised (services/poller.py). "Device Unreachable" is unchanged.
- Security tab / SecurityPanel / "Security posture" link removed; syslog "Security Event" alerts removed.
  Login, roles and HTTP hardening (auth.py, hardening.py) are kept.

## 2026-11-23 — login-401 cleanup
- `auth.py`: 401 now sends `WWW-Authenticate: Bearer`; credential-less requests (stale browser tabs) log one hint per 10 min.
- New `backend/manage.py` (list-users / reset-password / create-admin) for a lost first-start admin password.
- `.env.example`: removed a real InfluxDB token, replaced with a placeholder.

## 2026-11-23 (3) — optical false alarms on lab / virtual devices
- Removed as tickets (default alert policy, no per-device setup needed): `*Session Down*`, `SSH Unreachable/Unavailable`, `Optical Tx Laser Off`, `Monitoring Check Failed`. Existing open tickets of those types are auto-closed at start-up (5 closed on the supplied database).
- Optical monitoring (`services/optical.py`) no longer reports things that are not faults:
  * `no_optics: true` (or `simulated: true`) per device in devices.yaml / the device API = virtual platform, optics not polled, old optical alarms closed. All 5 devices in the supplied devices.yaml are flagged.
  * a port that has never carried light shows **Not in use** (grey) instead of "No light"/Critical; once it has carried light, losing it is a real LOS fault again. Remembered across restarts in `instance/optical_seen.json`.
  * admin-down ports are not alarmed; impossible readings (> +15 dBm, temperature outside -40..125 °C) are discarded.
  * Optical page shows why a device has no readings; "Why?" on an unused port says "not applicable".
- New `tests_optical_virtual.py` (in `run_tests.py`). Frontend rebuilt (`main.3e851c6a.js`).
- Still raised on purpose: real LOS on a port that had light, low Rx/Tx, hot optic, link flapping, OTDR faults, BGP/OSPF flaps.

## 2026-11-23 (4) — SSH stability (PE3-Arista "Pattern not detected", banner / WinError 10038)
- `services/ssh.py`: connecting no longer holds the global pool lock (one slow device used to stall all others); every connect/disconnect/config push now runs under the per-device lock, so a session is never closed in the middle of a command (cause of `WinError 10038`); transient connect errors are retried once; after a failed login other callers fail fast for 15 s instead of each waiting out its own timeout (cause of skipped poll cycles); longer connect/banner/auth/read timeouts and SSH keepalive. All configurable (see `.env.example`).
- New `tests_ssh_pool.py`.
