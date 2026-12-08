# NTA — Network Telemetry & Alerting

Rebuilt to match this pipeline exactly:

```
SNMP Trap / Telemetry Alert
           │
           ▼
     Flask Backend
           │
 Check threshold (LOS, Link Down)
           │
           ▼
  Create Ticket in Database
           │
           ▼
 Dashboard + Grafana + Email/Teams Alert
```

| Layer            | Technology                              |
|-------------------|------------------------------------------|
| Backend           | Python Flask                             |
| Monitoring        | PySNMP (trap listener) + gNMI (pygnmi)   |
| Troubleshooting   | Netmiko                                  |
| Database          | SQLite → PostgreSQL (SQLAlchemy, same code either way) |
| Graphs            | Grafana + InfluxDB                       |
| Frontend          | HTML, CSS, Bootstrap, JavaScript (no React/build step) |

## Project structure

```
NTA/
├── backend/
│   ├── app.py                    # Flask app entrypoint, starts background listeners
│   ├── config.py                 # All settings, read from .env
│   ├── db.py                     # SQLAlchemy instance
│   ├── models.py                 # Device, Alert, Ticket
│   ├── devices.yaml               # Seed device inventory (loaded once)
│   ├── requirements.txt
│   ├── services/
│   │   ├── snmp_trap_listener.py  # PySNMP: linkDown/linkUp traps
│   │   ├── gnmi_telemetry.py      # pygnmi: interface oper-status polling
│   │   ├── threshold_engine.py    # LOS/Link-Down check -> creates ticket
│   │   ├── netmiko_diagnostics.py # SSH troubleshooting commands
│   │   ├── influx_writer.py       # writes points for Grafana
│   │   └── notifier.py            # Email + Microsoft Teams alerts
│   └── routes/
│       ├── devices.py, alerts.py, tickets.py, dashboard.py
├── frontend/
│   ├── templates/                # Jinja2 + Bootstrap 5 (dashboard.html, tickets.html)
│   └── static/{css,js}/
└── grafana/
    └── nta_dashboard.json         # Importable Grafana dashboard (InfluxDB data source)
```

## How the pipeline works

1. **SNMP Trap / Telemetry Alert** — two independent sources feed the same pipeline:
   - `services/snmp_trap_listener.py` runs a PySNMP `NotificationReceiver` on a UDP port and
     decodes standard IF-MIB `linkDown`/`linkUp` traps.
   - `services/gnmi_telemetry.py` polls each device's gNMI target for
     `/interfaces/interface/state/oper-status` on an interval (swap in `.subscribe_stream()`
     for true push telemetry once your devices support it).
2. **Flask Backend** — both sources normalize their event into `(device, interface, oper_status, source)`
   and call `services/threshold_engine.process_interface_event(...)`.
3. **Check threshold (LOS, Link Down)** — `threshold_engine.py` checks `oper_status` against
   `Config.ALERTING_OPER_STATES` (`down`, `lowerLayerDown`, `los`, `testing`).
4. **Create Ticket in Database** — on a match, an `Alert` and a `Ticket` row are written via
   SQLAlchemy. Netmiko then runs read-only diagnostic commands automatically and attaches the
   output to the ticket.
5. **Dashboard + Grafana + Email/Teams Alert** — all fire from the same event:
   - Every sample (alerting or not) is written to InfluxDB (`influx_writer.py`) for Grafana.
   - The Flask dashboard (`/` and `/tickets`) polls the REST API every 5s and updates live.
   - `notifier.py` sends an email and/or a Microsoft Teams webhook card.

## Setup

### 1. Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: DB, InfluxDB, SMTP, Teams webhook, SNMP trap port, gNMI poll interval
```

Edit `devices.yaml` with your real device IPs, SNMP community strings, gNMI ports, and SSH
credentials (used by both gNMI polling and Netmiko diagnostics). This is loaded into the
database once, on first run only — after that, manage devices via `/api/devices`.

Run it:

```bash
python app.py
# Flask:            http://localhost:5000
# SNMP trap listener: UDP port from .env (default 1162 — use 1162, not 162, unless running as root)
```

> Point your devices' SNMP trap destination at this host's IP and port
> (`snmp-server host <this-ip> version 2c public udp-port 1162` on Cisco IOS, as an example).

### 2. PostgreSQL (optional — swap out SQLite)

```bash
# create the DB, then in backend/.env:
DATABASE_URL=postgresql+psycopg2://nta_user:nta_pass@localhost:5432/nta_db
```
No code changes needed — `models.py` and `db.py` are unchanged. Restart the app; `db.create_all()`
creates the schema in Postgres on first run.

### 3. InfluxDB

```bash
docker run -d -p 8086:8086 --name influxdb influxdb:2.7
```
Open http://localhost:8086, create an org/bucket, generate an API token, and put them in
`backend/.env` (`INFLUXDB_URL`, `INFLUXDB_TOKEN`, `INFLUXDB_ORG`, `INFLUXDB_BUCKET`).

### 4. Grafana

```bash
docker run -d -p 3000:3000 --name grafana grafana/grafana:latest
```
1. Add an InfluxDB data source pointing at the InfluxDB instance above (Flux query language).
2. Import `grafana/nta_dashboard.json` (Dashboards → Import → upload JSON).
3. Enable anonymous viewer access (or use a signed embed URL) and put the resulting dashboard
   URL in `backend/.env` as `GRAFANA_DASHBOARD_URL` — the Flask dashboard will iframe-embed it.

### 5. Email / Teams alerts

- Email: fill in `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `ALERT_EMAIL_FROM`,
  `ALERT_EMAIL_TO` in `.env`. Gmail needs an App Password, not your normal password.
- Teams: create an **Incoming Webhook** connector on the target Teams channel, paste the URL
  into `TEAMS_WEBHOOK_URL`.

Both are best-effort — a delivery failure is logged but never blocks ticket creation.

## Testing without real network hardware

- Simulate an SNMP trap with `snmptrap` (net-snmp tools):
  ```bash
  snmptrap -v2c -c public localhost:1162 '' 1.3.6.1.6.3.1.1.5.3 \
    1.3.6.1.2.1.2.2.1.2.1 s "GigabitEthernet0/1"
  ```
  (the source IP must match a `Device.ip` already in the database)
- gNMI polling and Netmiko diagnostics need a real or lab device (e.g. Cisco DevNet Sandbox,
  Juniper vMX, or GNS3/EVE-NG) — both fail gracefully (logged warning, no crash) if the device
  is unreachable, so the app runs fine even with zero live devices connected.
