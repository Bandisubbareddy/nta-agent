# Deploying NetFault Monitor

## Option A — Docker (recommended)

```bash
cp backend/.env.example backend/.env      # edit: ADMIN_PASSWORD, SMTP / Teams / SMS, SNMP community ...
docker compose up -d --build
docker compose logs -f nta                # first start prints the admin login if you left ADMIN_PASSWORD empty
```
Open `http://<server>:5000` and sign in. Data lives in two Docker volumes (`nta-data`, `nta-instance`) and survives upgrades.

**HTTPS (automatic certificate):** point a DNS name at the server, then in `backend/.env` set
`TRUST_PROXY=1` and `FORCE_HTTPS=1`, put `DOMAIN=nta.example.com` in a root `.env` file, set `NTA_BIND=127.0.0.1`, and run
`docker compose --profile tls up -d --build`.

**Upgrade:** `git pull` (or unpack the new package) → `docker compose up -d --build`. Back up first (below).

## Option B — plain server (systemd)

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r backend/requirements.txt gunicorn==22.0.0
(cd frontend && npm ci && npm run build)
cd backend && gunicorn -c gunicorn.conf.py wsgi:app
```
Run it as a non-root user behind nginx/Caddy for HTTPS. **Keep it at ONE worker** (the default in `gunicorn.conf.py`): pollers, listeners and live alert state live inside the process.
`python app.py` still works but is the development server only.

## Ports

| Port | Use |
|---|---|
| 5000/tcp | dashboard + API (put HTTPS in front) |
| 1162/udp | SNMP traps from devices |
| 5514/udp | syslog from devices |

Open only what you need; restrict 1162/5514 to your device subnets.

## Health checks

`GET /api/healthz` — process is up. `GET /api/readyz` — database reachable and the polling loops are alive (503 otherwise). Docker uses `readyz` for its health status; use either for your monitoring.

## Backups

* Automatic: a zip every `BACKUP_INTERVAL_HOURS` (default 24) in `BACKUP_DIR` (`/data/backups` in Docker), last `BACKUP_KEEP` (14) kept. Contains a consistent SQLite snapshot, `devices.yaml`, ownership/rotation/OTDR/protocol state and config baselines.
* On demand: `docker compose exec nta python backup.py` (or `python backup.py`).
* **Copy the zips off the server** (object storage / another host) — a backup on the same disk is not a backup.
* PostgreSQL (`DATABASE_URL=postgresql+psycopg2://…`): the zip does not dump it — use `pg_dump` / managed backups.
* Restore: stop the app, unzip, put `database/nta.db` back into the instance folder and `state/*` / `baselines/*` into the data folder, start.
* **Keep the secret key with the backup** (`/data/secret_key`, or your `SECRET_KEY`). Router passwords in `devices.yaml` are encrypted with a key derived from it; without it they must be re-entered.

## Logs

Console (JSON-file driver in Docker, rotated) and, with `LOG_DIR`, `nta.log` (10 MB × 5). Sign-ins and changes are in the **Admin → Audit log** tab.

## Sizing / limits

One process, 64 threads. Each open dashboard holds one live-stream thread (cap `SSE_MAX_CLIENTS`, default 100). Raise `GUNICORN_THREADS` together with it for more simultaneous viewers.

## Troubleshooting: endless `GET /api/events ... 401` in the log
Login is required for every `/api/*` call. A 401 flood with **no** `/api/auth/...` requests in between means a
browser tab is still running an old dashboard build (from before login existed). Close it, reopen the site and
hard-refresh (Ctrl+Shift+R); the sign-in page then appears. The server logs a one-line hint for this case.

Lost the first-start admin password? On the server, from `backend/`:

    python manage.py reset-password admin      # or: list-users / create-admin <name>


## Team confidentiality & passwords
* A team member signs in with their **e-mail** (create it in Admin → Team members). They only see their own team's tickets,
  alarms, logs and live alerts. Admin / Manager logins see everything. An operator whose e-mail is not in Settings → Users
  sees nothing until it is added. Changing someone's team (Settings → Users) applies on their next request.
* Everyone can change their own password with the key icon in the top bar. An admin can still reset anyone's password
  (Admin tab); that person is signed out everywhere.
* After handing out a password, ask people to change it on first sign-in.
