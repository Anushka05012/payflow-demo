"""Run PayFlow's incident story on the local stack, in real time, so every tool produces real data.

    python ops/scenario.py setup            start the stack, release the baseline, add 4M historical payments
    python ops/scenario.py db-incident      traffic + release the fees change, whose migration locks payments
    python ops/scenario.py deploy-incident  traffic + release the currency change, wait for the alert, roll back
    python ops/scenario.py all              all three, with a 50-minute quiet gap between the incidents
    python ops/scenario.py reset            stop the stack and delete its data (Postgres, Loki, Prometheus)

What each tool records:
    GitHub Actions  CI for every commit (tests, migrations against PostgreSQL, staging deploy)
    deploy script   deploy.started / deploy.succeeded events with commit SHAs, sent to AEIP
    PostgreSQL      lock waits, lock timeouts and slow statements, shipped to Loki by Grafana Alloy
    payflow-api     JSON error logs with stack traces, shipped to Loki
    Prometheus      request and error counters; alert rules
    Alertmanager    firing and resolved alerts, sent to AEIP's webhook

AEIP separates incidents after 45 quiet minutes, which is why `all` waits 50 minutes between them. The
two incidents can also be run at different times: `db-incident` first, `deploy-incident` later.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from deploy import API_URL, ROOT, deploy, git  # noqa: E402
from traffic import Traffic  # noqa: E402

HISTORY_ROWS = 4_000_000
QUIET_MINUTES = 50
ALERTMANAGER = "http://localhost:9093"

# The releases the story uses, found by commit subject (override with --baseline/--fees/--bad).
RELEASES = {
    "baseline": "ops: production-like stack",
    "fees": "fix: backfill fees from the amount_paise column",
    "bad": "feat: settle every payment in INR",
}


def find_commit(prefix: str) -> str:
    for line in git("log", "--format=%H %s", "HEAD").splitlines():
        sha, _, subject = line.partition(" ")
        if subject.startswith(prefix):
            return sha
    raise SystemExit(f"No commit whose subject starts with {prefix!r} in this branch's history.")


def say(text: str) -> None:
    print(f"\n{time.strftime('%H:%M:%S')}  {text}", flush=True)


def wait(seconds: float, traffic: Traffic | None = None, every: float = 30) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(every, left))
        if traffic:
            print(f"{time.strftime('%H:%M:%S')}    traffic: {traffic.summary()}", flush=True)


def psql(sql: str) -> str:
    result = subprocess.run(["docker", "compose", "exec", "-T", "payflow-db", "psql", "-U", "payflow", "-d", "payflow",
                             "-tAc", sql], cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"psql failed: {result.stderr.strip()}")
    return result.stdout.strip()


def current_version() -> str | None:
    try:
        with urllib.request.urlopen(f"{API_URL}/health", timeout=3) as response:
            return json.loads(response.read()).get("version")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def firing_alerts() -> set[str]:
    try:
        with urllib.request.urlopen(f"{ALERTMANAGER}/api/v2/alerts?active=true", timeout=5) as response:
            return {alert["labels"]["alertname"] for alert in json.loads(response.read())}
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return set()


def require(version: str) -> None:
    if current_version() != version[:7]:
        raise SystemExit(f"payflow-api is not running {version[:7]} (found {current_version()}). Run the earlier step first.")


def setup(releases: dict[str, str]) -> None:
    say("Starting the stack (PostgreSQL, Loki, Alloy, Prometheus, Alertmanager, Grafana)")
    if subprocess.run(["docker", "compose", "up", "-d", "payflow-db", "loki", "alloy", "prometheus", "alertmanager",
                       "grafana"], cwd=ROOT).returncode != 0:
        raise SystemExit("docker compose up failed: is Docker running?")
    for _ in range(60):
        if subprocess.run(["docker", "compose", "exec", "-T", "payflow-db", "pg_isready", "-U", "payflow"], cwd=ROOT,
                          capture_output=True).returncode == 0:
            break
        time.sleep(2)
    time.sleep(5)  # let Alloy discover the containers before the first release
    say("Releasing the baseline")
    if deploy(releases["baseline"]) != 0:
        raise SystemExit("baseline release failed")
    have = int(psql("SELECT count(*) FROM payments"))
    if have < HISTORY_ROWS:
        say(f"Adding {HISTORY_ROWS - have:,} historical payments (about a minute)")
        psql("INSERT INTO payments (idempotency_key, customer, amount_paise, currency, charge_id, created_at) "
             "SELECT 'hist-' || g, 'c-' || (g % 5000), 500 + (g::bigint * 7919) % 250000, 'INR', 'ch_hist_' || g, "
             f"now() - make_interval(secs => g) FROM generate_series({have + 1}, {HISTORY_ROWS}) g "
             "ON CONFLICT (idempotency_key) DO NOTHING")
    say(f"Ready: payflow-api {current_version()} with {int(psql('SELECT count(*) FROM payments')):,} payments")


def db_incident(releases: dict[str, str]) -> None:
    require(releases["baseline"])
    traffic = Traffic().start()
    say("Customer traffic started (4 requests/s). Two minutes of normal operation first.")
    wait(120, traffic)
    say("Releasing the fees change. Its migration backfills every payment inside one transaction, "
        "which locks the payments table.")
    deploy(releases["fees"])
    say("Watching recovery for three minutes")
    wait(180, traffic)
    traffic.stop()
    say(f"Database incident done. Alerts firing now: {', '.join(sorted(firing_alerts())) or 'none'}")


def deploy_incident(releases: dict[str, str]) -> None:
    require(releases["fees"])
    traffic = Traffic().start()
    say("Customer traffic started (4 requests/s). One minute of normal operation first.")
    wait(60, traffic)
    say("Releasing the currency change (its CI run was green)")
    deploy(releases["bad"])
    released = time.monotonic()
    while time.monotonic() - released < 240 and "PayFlowPaymentErrors" not in firing_alerts():
        wait(15, traffic, every=15)
    say(f"Alerts firing: {', '.join(sorted(firing_alerts())) or 'none yet'}. On-call investigates...")
    wait(max(0.0, 420 - (time.monotonic() - released)), traffic)
    say("Rolling back to the previous release")
    deploy(releases["fees"], rollback=True)
    say("Watching recovery for three minutes")
    wait(180, traffic)
    traffic.stop()
    say(f"Deploy incident done. Alerts firing now: {', '.join(sorted(firing_alerts())) or 'none'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["setup", "db-incident", "deploy-incident", "all", "reset"])
    for name, subject in RELEASES.items():
        parser.add_argument(f"--{name}", help=f"commit to use (default: the one titled '{subject}...')")
    args = parser.parse_args()
    if args.step == "reset":
        return subprocess.run(["docker", "compose", "down", "-v"], cwd=ROOT).returncode
    releases = {name: getattr(args, name) or find_commit(subject) for name, subject in RELEASES.items()}
    for name, sha in releases.items():
        print(f"{name:>8}: {git('log', '-1', '--format=%h %s', sha)}")
    if args.step in ("setup", "all"):
        setup(releases)
    if args.step in ("db-incident", "all"):
        db_incident(releases)
    if args.step == "all":
        say(f"Quiet for {QUIET_MINUTES} minutes so AEIP sees two separate incidents")
        wait(QUIET_MINUTES * 60, every=300)
    if args.step in ("deploy-incident", "all"):
        deploy_incident(releases)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
