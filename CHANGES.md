
## 2026-11-23 (2) — login screen actually wired in
- `frontend/src/index.js` now mounts `<AuthGate>` (it was never mounted, so the app ran without signing in and every call was 401).
- `App.jsx`: Admin tab (admin role only: users, audit log, password change) and a Sign-out button.
- `services/pipeline.py`: fixed `UnboundLocalError: _influx_down_until` (missing `global`) that broke Ping/CPU health checks.
- Frontend rebuilt (`main.157c8d97.js`).

## 2026-11-23 (3) — Admin tab rebuilt
- Fixed: Admin page could not scroll (its container had no height limit inside the non-scrolling main area), so after the first account the "Add account" form was pushed off-screen and more users could not be added.
- New layout: page-level scrolling, stat cards, search + role filter, sticky table headers, scrollable user list and audit log, responsive on narrow screens.
- "Add user" is now a dialog (show/hide + generate password, inline validation, "Add another after saving").
- Reset password and Delete use proper dialogs instead of browser prompt/confirm.
- You can no longer change/disable your own account from the table (server already blocked the last admin).
- Frontend rebuilt (`main.8731339f.js`).

## 2026-11-23 (4) — Team in Admin, auto-resolve after diagnosis, resolved tickets hidden
- Admin tab: new **Team members** section (all people from Settings → Users / Ownership). Add / remove people, change their team,
  and create a dashboard login for them (sign-in = their email). Access follows the team:
  team members (Hardware, Optical, Interface, Routing, Security, Config, Performance, Connectivity) → **operator**;
  Manager (owner) and Admin (escalation) → **admin**. Changing someone's team updates their login role.
- When a diagnosis finishes, its ticket (and alarm/incident) is resolved automatically (`routes/diagnostics.py`).
  Turn off with `AUTO_RESOLVE_ON_DIAGNOSIS=false` in backend/.env. If the fault is still present, the collector raises it again as a new ticket.
- Resolved tickets are no longer listed (API hides them unless `?include_resolved=1`; Tickets tab has no Resolved filter/count).
- Frontend rebuilt (`main.*.js`).

## 2026-11-23 (5) — one timer for all device checks
- New `CHECK_INTERVAL=<seconds>` in backend/.env: reachability, health, routing (BGP/OSPF/LLDP), optical and topology checks all use it (min 5 s; topology never below 60 s). Unset = the old separate settings still apply (`services/intervals.py`).

## 2026-11-23 (6) — every alarm gets a ticket; Overview time settings apply everywhere
- **One ticket per alarm** (Settings → Tickets, default ON; env `TICKET_PER_ALARM`). Previously related alarms on the same/adjacent device were
  merged into ONE shared ticket, so the Alarms list showed more rows than the Tickets tab. Now each alarm has its own ticket and its own assignee.
  Alarms already sharing a ticket are split automatically the next time the Tickets list loads (new tickets are auto-assigned, no email sent).
  Turn it off to go back to grouped tickets (Correlation window then applies).
- **Overview "Time range" and "Auto-refresh" now apply to the whole dashboard** (`utils/dashboardPrefs.js`):
  all auto-refreshing pages (alarms/tickets/devices backstop, Optical, Ownership, Owner review, Topology, Device detail, Ticket metrics)
  use the Auto-refresh timer (Off = no timed refresh; live updates and refresh-on-focus still work); Logs shows the chosen time range.
  Open alarms and tickets are never hidden by the time range.
- Tests: new `tests_ticket_per_alarm.py`; older grouping tests pin grouped mode.
