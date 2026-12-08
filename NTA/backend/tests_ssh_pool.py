"""
Tests for the SSH connection pool (services/ssh.py): no pile-ups on a failing device, one slow
device does not block the others, a session is never closed while a command runs on it.
Run:  python tests_ssh_pool.py     (uses a fake ConnectHandler; no device or network needed)
"""
import os, sys, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["SSH_FAIL_COOLDOWN"] = "1"
os.environ["SSH_CONNECT_RETRIES"] = "2"
from services import ssh

n = 0
def ok(msg):
    global n; n += 1; print(f"{n:>2} ok: {msg}")

CONNECTS = {"count": 0}
class FakeConn:
    def __init__(self, delay=0, fail=False, **kw):
        CONNECTS["count"] += 1
        time.sleep(delay)
        if fail:
            raise OSError("Error reading SSH protocol banner")
        self.alive, self.busy, self.closed_while_busy = True, False, False
    def is_alive(self): return self.alive
    def send_command(self, cmd, **kw):
        self.busy = True; time.sleep(0.3); self.busy = False
        return f"out:{cmd}"
    def disconnect(self):
        if self.busy: self.closed_while_busy = True
        self.alive = False

behaviour = {}
def fake_handler(**params):
    return FakeConn(**behaviour.get(params["host"], {}))
ssh.ConnectHandler = fake_handler
time.sleep = time.sleep
def dev(i, host): return {"id": f"d{i}", "name": f"D{i}", "ip": host, "device_type": "arista_eos", "ssh_user": "u", "ssh_pass": "p"}

# 1. normal command + pooled reuse
a = dev(1, "1.1.1.1")
assert ssh.run_command(a, "show x") == "out:show x"
ssh.run_command(a, "show y")
assert CONNECTS["count"] == 1
ok("session is pooled and reused")

# 2. a failing device: only the first caller pays the connect timeout, the rest fail fast
b = dev(2, "2.2.2.2"); behaviour["2.2.2.2"] = {"fail": True}
CONNECTS["count"] = 0
t0 = time.monotonic()
errs = []
def call():
    try: ssh.run_command(b, "show x")
    except Exception as e: errs.append(str(e))
ts = [threading.Thread(target=call) for _ in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
assert len(errs) == 8
assert CONNECTS["count"] == ssh.SSH_CONNECT_RETRIES, CONNECTS     # 1 failed login (2 attempts), 7 fast failures
assert any("a moment ago" in e for e in errs)
ok(f"8 queued callers on a dead device -> {CONNECTS['count']} connect attempts, not 8 x retries")

# 3. after the cooldown it tries again and recovers
time.sleep(1.2); behaviour["2.2.2.2"] = {}
assert ssh.run_command(b, "show x") == "out:show x"
ok("recovers after the cooldown")

# 4. a slow-to-login device does not block other devices
c = dev(3, "3.3.3.3"); behaviour["3.3.3.3"] = {"delay": 1.5}
th = threading.Thread(target=lambda: ssh.run_command(c, "show x")); th.start(); time.sleep(0.2)
t0 = time.monotonic(); ssh.run_command(a, "show z"); took = time.monotonic() - t0
th.join()
assert took < 1.0, took
ok(f"slow login on one device did not stall another ({took:.2f}s)")

# 5. disconnect() waits for a running command instead of closing the socket under it
conn = ssh._pool["d1"]
runner = threading.Thread(target=lambda: ssh.run_command(a, "show slow")); runner.start(); time.sleep(0.1)
ssh.disconnect("d1"); runner.join()
assert not conn.closed_while_busy
ok("disconnect() never closes a session in the middle of a command")

print(f"\nALL {n} CHECKS PASSED")
