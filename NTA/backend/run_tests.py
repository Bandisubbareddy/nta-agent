"""Run every test suite:  python run_tests.py   (exit code 0 = all passed)"""
import subprocess, sys, os
here = os.path.dirname(os.path.abspath(__file__))
suites = ["tests_auth.py", "tests_team_scope.py", "tests_routing_optical.py", "tests_protocols.py", "tests_rotation.py", "tests_dedupe.py", "tests_ticket_pipeline.py", "tests_alert_policy.py", "tests_optical_virtual.py", "tests_ssh_pool.py", "tests_ticket_per_alarm.py"]
failed = []
for s in suites:
    r = subprocess.run([sys.executable, s], cwd=here, capture_output=True, text=True)
    print(f"{'PASS' if r.returncode == 0 else 'FAIL'}  {s}")
    if r.returncode:
        failed.append(s); print((r.stdout + r.stderr)[-1500:])
sys.exit(1 if failed else 0)
