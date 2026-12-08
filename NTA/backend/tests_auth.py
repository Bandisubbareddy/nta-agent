"""
Security / production-readiness tests against the REAL Flask app:
login, roles, lockout, token revocation, audit log, command guards,
security headers, health probes, credential encryption, backup.
Run:  python tests_auth.py
"""
import os, sys, tempfile, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp()
os.environ.update({
    "DATABASE_URL": f"sqlite:///{tmp}/t.db", "AUTH_ENABLED": "true", "ADMIN_USERNAME": "boss",
    "ADMIN_PASSWORD": "Correct-Horse-9", "SECRET_KEY": "x" * 48, "DATA_DIR": tmp, "BACKUP_DIR": f"{tmp}/bk",
    "PROTOCOL_MEMORY_FILE": f"{tmp}/mem.json", "DEVICES_YAML": f"{tmp}/devices.yaml", "LOGIN_MAX_FAILURES": "5",
})
open(f"{tmp}/devices.yaml", "w").write("devices:\n- name: R1\n  ip: 10.1.1.1\n  device_type: cisco_ios\n  username: u\n  password: p\n")

import app as nta, store, models, auth
from services import notifier
notifier.notify = lambda *a, **k: None
c = nta.app.test_client()

n = 0
def ok(msg):
    global n; n += 1; print(f"{n:>2} ok: {msg}")

def login(u, p, client=None):
    return (client or c).post("/api/auth/login", json={"username": u, "password": p})

def H(tok): return {"Authorization": f"Bearer {tok}"}

# 1 — closed by default
assert c.get("/api/devices").status_code == 401
assert c.get("/api/tickets").status_code == 401
assert c.post("/api/diagnostics/apply-fix", json={}).status_code == 401
assert c.get("/api/healthz").status_code == 200 and c.get("/api/readyz").status_code == 200
ok("every API call needs a login (devices, tickets, apply-fix); only health probes are open")

# 2 — login
assert login("boss", "wrong-password").status_code == 401
r = login("boss", "Correct-Horse-9"); assert r.status_code == 200
admin = r.get_json()["token"]
assert c.get("/api/devices", headers=H(admin)).status_code == 200
assert c.get("/api/devices", headers=H(admin + "x")).status_code == 401
ok("wrong password rejected, right password gives a token, tampered token rejected")

# 3 — the stored password is a hash, devices never leak their SSH password
with nta.app.app_context():
    u = models.AuthUser.query.filter_by(username="boss").first()
    assert "Correct-Horse" not in u.password_hash and u.password_hash.startswith(("scrypt:", "pbkdf2:"))
body = c.get("/api/devices", headers=H(admin)).get_data(as_text=True)
assert "ssh_pass" not in body and '"p"' not in body
ok("passwords are stored hashed; the device API never returns SSH passwords")

# 4 — roles
def mk(name, role):
    r = c.post("/api/auth/users", json={"username": name, "password": "Passw0rd-" + name, "role": role}, headers=H(admin))
    assert r.status_code == 201, r.get_data(as_text=True)
    return login(name, "Passw0rd-" + name).get_json()["token"]
viewer, operator = mk("vera", "viewer"), mk("olga", "operator")
dev_id = store.get_all_devices()[0]["id"]
assert c.get("/api/devices", headers=H(viewer)).status_code == 200
assert c.patch("/api/alerts/none/resolve", headers=H(viewer)).status_code == 403
assert c.patch("/api/alerts/none/resolve", headers=H(operator)).status_code == 404       # allowed, alert just doesn't exist
assert c.post("/api/devices", json={"name": "X", "ip": "9.9.9.9"}, headers=H(operator)).status_code == 403
assert c.put(f"/api/devices/{dev_id}", json={"name": "R1"}, headers=H(operator)).status_code == 403
assert c.delete(f"/api/devices/{dev_id}", headers=H(operator)).status_code == 403
assert c.get("/api/users", headers=H(viewer)).status_code == 403          # contact phones / e-mails
assert c.patch("/api/settings", json={}, headers=H(operator)).status_code == 403
assert c.post("/api/diagnostics/apply-fix", json={"deviceId": dev_id, "commands": ["no shutdown"]}, headers=H(operator)).status_code == 403
assert c.get("/api/audit", headers=H(operator)).status_code == 403
assert c.get("/api/auth/users", headers=H(viewer)).status_code == 403
ok("viewer = read only; operator cannot touch devices/credentials/settings/Apply Fix/users/audit")

# 5 — command guards
def cmd(tok, text): return c.post(f"/api/devices/{dev_id}/command", json={"command": text}, headers=H(tok))
for bad in ("reload", "configure terminal", "show clock; reload", "show run\nreload", "show run | redirect flash:x",
            "write erase", "show version `id`"):
    assert cmd(admin, bad).status_code == 400, bad
fix = lambda cmds: c.post("/api/diagnostics/apply-fix", json={"deviceId": dev_id, "commands": cmds}, headers=H(admin))
for bad in (["reload"], ["interface Gi0/1", "shutdown", "write erase"], ["no router bgp 65000"], ["username x password y"],
            ["delete flash:config"], ["a\nreload"], []):
    assert fix(bad).status_code == 400, bad
ok("the CLI box is read-only; Apply Fix refuses reload / erase / delete flash / user changes / multi-line tricks")

# 6 — lockout
atk = nta.app.test_client()
for _ in range(5):
    assert login("olga", "nope-nope-nope", atk).status_code == 401
r = login("olga", "Passw0rd-olga", atk)
assert r.status_code == 429, r.status_code
auth._fails.clear()
ok("5 wrong passwords lock the account/IP out (even the right password is refused)")

# 7 — password change kills old tokens; policy
assert c.post("/api/auth/change-password", json={"current": "Passw0rd-vera", "new": "short"}, headers=H(viewer)).status_code == 400
r = c.post("/api/auth/change-password", json={"current": "Passw0rd-vera", "new": "Brand-new-pass-1"}, headers=H(viewer))
assert r.status_code == 200
assert c.get("/api/devices", headers=H(viewer)).status_code == 401, "old token must stop working"
assert c.get("/api/devices", headers=H(r.get_json()["token"])).status_code == 200
ok("password policy enforced; changing a password signs out the old sessions")

# 8 — admin safety rails
with nta.app.app_context():
    boss_id = models.AuthUser.query.filter_by(username="boss").first().id
assert c.delete(f"/api/auth/users/{boss_id}", headers=H(admin)).status_code == 400
assert c.patch(f"/api/auth/users/{boss_id}", json={"role": "viewer"}, headers=H(admin)).status_code == 400
assert c.patch(f"/api/auth/users/{boss_id}", json={"disabled": True}, headers=H(admin)).status_code == 400
with nta.app.app_context():
    oid = models.AuthUser.query.filter_by(username="olga").first().id
assert c.patch(f"/api/auth/users/{oid}", json={"disabled": True}, headers=H(admin)).status_code == 200
assert c.get("/api/devices", headers=H(operator)).status_code == 401
ok("last admin cannot be deleted/demoted/disabled; a disabled user is signed out immediately")

# 9 — audit
rows = c.get("/api/audit?limit=500", headers=H(admin)).get_json()
text = " ".join(f"{r['username']} {r['method']} {r['path']} {r['status']} {r['detail']}" for r in rows)
assert "bad credentials" in text and "locked out" in text, text
assert any(r["method"] == "POST" and r["path"] == "/api/auth/users" and r["status"] == 201 and r["username"] == "boss" for r in rows)
assert any(r["method"] == "DELETE" and r["status"] == 400 for r in rows)
assert "Correct-Horse" not in text and "Passw0rd" not in text
ok("audit log records logins (good/bad/locked) and every change — with no passwords in it")

# 10 — SSE ticket
assert c.get("/api/events").status_code == 401
tk = c.post("/api/auth/sse-ticket", headers=H(admin)).get_json()["ticket"]
r = c.get(f"/api/events?ticket={tk}", buffered=False); assert r.status_code == 200; r.close()
assert c.get(f"/api/devices?ticket={tk}").status_code == 401, "a stream ticket must not work on other endpoints"
ok("live stream uses a short-lived ticket that only works for /api/events")

# 11 — headers, errors, public ack link
r = c.get("/api/devices", headers=H(admin))
assert r.headers["X-Content-Type-Options"] == "nosniff" and "frame-ancestors" in r.headers["Content-Security-Policy"]
assert r.headers["Cache-Control"] == "no-store"
r = c.get("/api/does-not-exist", headers=H(admin)); assert r.status_code == 404 and r.is_json
assert c.get("/api/ownership/ack/TKT-1?t=bad").status_code == 400          # reachable without login, rejects a bad token
r = c.post("/api/devices", data="x" * (3 * 1024 * 1024), headers={**H(admin), "Content-Type": "application/json"})
assert r.status_code == 413
assert "Traceback" not in c.get("/api/tickets/zzz", headers=H(admin)).get_data(as_text=True)
ok("security headers + CSP, JSON errors without stack traces, 2 MB request cap, emailed ack link still works")

# 12 — credentials encrypted at rest
enc = store.encrypt_secret("s3cret-pass")
assert enc.startswith("enc:v1:") and "s3cret" not in enc and store.decrypt_secret(enc) == "s3cret-pass"
assert store.decrypt_secret("plain-old") == "plain-old"
store.add_device({"name": "R9", "ip": "10.9.9.9", "device_type": "cisco_ios", "ssh_user": "u", "ssh_pass": "Sup3r-Secret"})
raw = open(f"{tmp}/devices.yaml").read()
assert "Sup3r-Secret" not in raw and "enc:v1:" in raw
assert oct(os.stat(f"{tmp}/devices.yaml").st_mode & 0o777) == "0o600"
store._devices.clear(); store.load_devices_from_yaml()
assert store.get_device_by_name("R9")["ssh_pass"] == "Sup3r-Secret"
ok("router passwords are encrypted in devices.yaml (file is 0600) and still work after a restart")

# 13 — backup
from services import backup
path = backup.run_backup(nta.app)
names = zipfile.ZipFile(path).namelist()
assert "database/nta.db" in names and any(n.startswith("state/devices") for n in names), names
ok("backup zip contains a consistent database snapshot + device/state files")

print(f"\nALL OK ({n} checks)")
