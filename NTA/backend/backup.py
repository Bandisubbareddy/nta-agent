"""Run one backup now:   python backup.py      (cron / systemd timer friendly)"""
import sys
import app as nta

if __name__ == "__main__":
    from services import backup
    print(backup.run_backup(nta.app))
    sys.exit(0)
