"""
Scheduled backups: one zip per run containing a consistent snapshot of the
database (SQLite online-backup API) plus every state file the app keeps
(devices.yaml, ownership/rotation/routing config, OTDR results, manual links,
protocol memory, settings, config baselines). Old zips are pruned.

PostgreSQL is not dumped from here (use pg_dump / managed backups); the state
files are still included.
"""
import os
import time
import shutil
import sqlite3
import logging
import tempfile
import zipfile
import threading
from datetime import datetime

log = logging.getLogger("nta.backup")

BACKUP_DIR = os.getenv("BACKUP_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backups"))
KEEP = int(os.getenv("BACKUP_KEEP", "14"))
INTERVAL_H = float(os.getenv("BACKUP_INTERVAL_HOURS", "24"))


def _state_files():
    files = []
    try:
        from services import ownership, optical, settings, topology, protocols, drift
        files += [ownership._CFG_PATH, ownership._ROUTING_PATH, ownership._ROTATION_PATH,
                  optical._OTDR_PATH, settings._PATH, topology._MANUAL_PATH, protocols.MEMORY_PATH]
        base = drift.BASELINE_DIR
    except Exception as e:
        log.warning("backup: could not list every state file: %s", e)
        base = None
    try:
        from services import user_guard
        files.append(user_guard.BACKUP_PATH)
    except Exception:
        pass
    files.append(os.getenv("DEVICES_YAML", "devices.yaml"))
    files = [os.path.abspath(f) for f in files if f and os.path.isfile(f)]
    return files, (os.path.abspath(base) if base and os.path.isdir(base) else None)


def run_backup(app) -> str:
    """Create one backup zip and return its path."""
    from db import db
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    out = os.path.join(BACKUP_DIR, f"nta-backup-{stamp}.zip")
    tmpdir = tempfile.mkdtemp(prefix="nta-bk-")
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            with app.app_context():
                url = db.engine.url
                if url.drivername.startswith("sqlite") and url.database and url.database != ":memory:":
                    snap = os.path.join(tmpdir, "nta.db")
                    src = sqlite3.connect(url.database)
                    dst = sqlite3.connect(snap)
                    with dst:
                        src.backup(dst)
                    src.close(); dst.close()
                    z.write(snap, "database/nta.db")
                else:
                    z.writestr("database/README.txt", "Database is not SQLite - back it up with pg_dump / your DBA tooling.\n")
            files, base = _state_files()
            for f in files:
                z.write(f, "state/" + os.path.basename(f))
            if base:
                for name in os.listdir(base):
                    p = os.path.join(base, name)
                    if os.path.isfile(p):
                        z.write(p, "baselines/" + name)
        try:
            os.chmod(out, 0o600)
        except OSError:
            pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    _prune()
    log.info("Backup written: %s", out)
    return out


def _prune():
    try:
        zips = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith("nta-backup-") and f.endswith(".zip"))
        for old in zips[:-KEEP] if KEEP > 0 else []:
            os.remove(os.path.join(BACKUP_DIR, old))
    except OSError as e:
        log.warning("backup prune failed: %s", e)


def start_scheduler(app):
    if INTERVAL_H <= 0:
        log.info("Automatic backups disabled (BACKUP_INTERVAL_HOURS=0)")
        return

    def loop():
        time.sleep(90)                                   # let the app settle, then back up and repeat
        while True:
            try:
                run_backup(app)
            except Exception as e:
                log.error("Scheduled backup failed: %s", e)
            time.sleep(INTERVAL_H * 3600)

    threading.Thread(target=loop, daemon=True, name="backup").start()
    log.info("Automatic backups every %sh -> %s (keeping %d)", INTERVAL_H, BACKUP_DIR, KEEP)
