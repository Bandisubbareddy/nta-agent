"""Admin maintenance commands (run on the server, from backend/):

    python manage.py list-users                 show dashboard login accounts
    python manage.py reset-password [username]  set a new password (default user: admin)
    python manage.py create-admin <username>    create / promote an admin account

Use this when the one-time first-start password was missed or forgotten.
"""
import os
import sys
import getpass
from datetime import datetime

os.environ.setdefault("NTA_MANAGE", "1")
import app as nta                      # noqa: E402  (wires the database exactly like the server)
import auth                            # noqa: E402
import models                          # noqa: E402
from db import db                      # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402


def _ask_password():
    while True:
        pw = getpass.getpass("New password (min %d chars): " % auth.MIN_PASSWORD)
        if len(pw) < auth.MIN_PASSWORD:
            print("Too short."); continue
        if pw != getpass.getpass("Repeat: "):
            print("Does not match."); continue
        return pw


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    with nta.app.app_context():
        db.create_all()
        if cmd == "list-users":
            for u in models.AuthUser.query.order_by(models.AuthUser.username):
                print(f"{u.username:20s} {u.role:9s} {'DISABLED' if u.disabled else 'active':9s} last_login={u.last_login}")
        elif cmd in ("reset-password", "create-admin"):
            name = (argv[2] if len(argv) > 2 else "admin").strip().lower()
            u = models.AuthUser.query.filter_by(username=name).first()
            if cmd == "reset-password" and not u:
                print(f"No such user '{name}'. Use list-users."); return 1
            pw = _ask_password()
            if not u:
                u = models.AuthUser(username=name, role="admin", created_at=datetime.utcnow().isoformat())
                db.session.add(u)
            u.password_hash = generate_password_hash(pw)
            u.disabled = False
            if cmd == "create-admin":
                u.role = "admin"
            db.session.commit()
            print(f"OK - '{name}' can now sign in (existing sessions of that user are signed out).")
        else:
            print(__doc__); return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
