"""
Safety net for the Users list (Settings -> Users).

The users live in the SQL `users` table. If that database file is ever replaced,
recreated in another folder or deleted, the table comes back EMPTY and every owner /
escalation / team-rotation reference in ownership.json points at nobody.

  * export_users()      writes instance/users_backup.json after every change
                        (and on start-up, when there are users).
  * restore_if_empty()  on start-up, if the table is empty but that file has users,
                        puts them back (same ids, so ownership.json keeps working).

Never overwrites existing users and never exports an empty list over a good copy.
"""
import os
import json
import logging

log = logging.getLogger("nta.user_guard")

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_PATH = os.path.join(_BASE, "instance", "users_backup.json")


def export_users(app) -> int:
    import models
    with app.app_context():
        rows = [u.to_dict() for u in models.User.query.order_by(models.User.id).all()]
    if not rows:
        return 0                      # never replace a good copy with "nothing"
    os.makedirs(os.path.dirname(BACKUP_PATH), exist_ok=True)
    tmp = BACKUP_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1, ensure_ascii=False)
    os.replace(tmp, BACKUP_PATH)
    return len(rows)


def restore_if_empty(app) -> int:
    import models
    from db import db
    if not os.path.isfile(BACKUP_PATH):
        return 0
    with app.app_context():
        if models.User.query.count() > 0:
            return 0
        try:
            with open(BACKUP_PATH, encoding="utf-8") as f:
                rows = json.load(f)
        except Exception as e:
            log.warning("users backup unreadable: %s", e)
            return 0
        cols = {c.name for c in models.User.__table__.columns}
        n = 0
        for r in rows:
            try:
                db.session.add(models.User(**{k: v for k, v in r.items() if k in cols}))
                n += 1
            except Exception as e:
                log.warning("skip user %s: %s", r.get("username"), e)
        db.session.commit()
        log.warning("Users table was EMPTY — restored %d user(s) from %s", n, BACKUP_PATH)
        return n
