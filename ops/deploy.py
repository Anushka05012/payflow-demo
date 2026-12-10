"""Release a commit of PayFlow to the local production stack and report the release to AEIP.

    python ops/deploy.py <commit>              build, run pending migrations, roll out
    python ops/deploy.py <commit> --rollback   roll back to an earlier commit (no migrations)

1. Build the image payflow-api:<sha7> from `git archive <commit>`: exactly the committed code, never the
   working tree.
2. Run pending migrations with that image (docker compose run payflow-migrate).
3. Replace the payflow-api container and wait until /health reports the new version.
4. Send deploy.started and deploy.succeeded (or deploy.failed) to AEIP's events API, with the commit SHA,
   so AEIP can link production errors to the exact commits a release shipped.

Settings (environment variables):
    AEIP_API_URL      default http://localhost:8001
    AEIP_REPOSITORY   default: owner/name of the `origin` remote
    AEIP_INGEST_KEY   only if AEIP requires it
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API_URL = "http://localhost:8080"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def repository() -> str:
    if os.getenv("AEIP_REPOSITORY"):
        return os.environ["AEIP_REPOSITORY"]
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(\.git)?$", git("remote", "get-url", "origin"))
    if not match:
        raise SystemExit("Set AEIP_REPOSITORY=owner/name (the origin remote is not on GitHub).")
    return match.group(1)


def report(kind: str, sha: str, title: str, message: str = "", **attributes) -> None:
    """Send one deploy event to AEIP. A release must not fail because AEIP is down, so errors only warn."""
    base = os.getenv("AEIP_API_URL", "http://localhost:8001").rstrip("/")
    repo = repository()
    now = datetime.now(timezone.utc)
    event = {"id": f"payflow-deploy-{sha[:7]}-{kind}-{int(now.timestamp())}", "source": "deploy", "kind": kind,
             "time": now.isoformat(timespec="seconds"), "title": title, "message": message,
             "service": "payflow-api", "environment": "production", "commit": sha,
             "url": f"https://github.com/{repo}/commit/{sha}",
             "severity": "error" if kind == "deploy.failed" else "info",
             "attributes": {"provider": "payflow-deploy", **attributes}}
    headers = {"Content-Type": "application/json"}
    if os.getenv("AEIP_INGEST_KEY"):
        headers["X-AEIP-Key"] = os.environ["AEIP_INGEST_KEY"]
    request = urllib.request.Request(f"{base}/api/events?repository={repo}", data=json.dumps(event).encode(),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            json.loads(response.read())
        print(f"  reported {kind} to AEIP ({repo})")
    except (urllib.error.URLError, OSError) as exc:
        print(f"  warning: could not report {kind} to AEIP at {base}: {exc}", file=sys.stderr)


def compose(*args: str, version: str) -> int:
    env = {**os.environ, "PAYFLOW_VERSION": version}
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, env=env).returncode


def build(sha: str, version: str) -> None:
    archive = subprocess.Popen(["git", "archive", "--format=tar", sha], cwd=ROOT, stdout=subprocess.PIPE)
    result = subprocess.run(["docker", "build", "-q", "-t", f"payflow-api:{version}", "--build-arg",
                             f"PAYFLOW_VERSION={version}", "-"], stdin=archive.stdout, capture_output=True, text=True)
    archive.wait()
    if result.returncode != 0:
        raise RuntimeError(f"image build failed:\n{result.stderr[-2000:]}")


def wait_for_version(version: str, timeout: float = 60) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{API_URL}/health", timeout=3) as response:
                if json.loads(response.read()).get("version") == version:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(1)
    return False


def deploy(commit: str, rollback: bool = False) -> int:
    sha = git("rev-parse", f"{commit}^{{commit}}")
    version, subject = sha[:7], git("log", "-1", "--format=%s", sha)
    action = "Rolling back to" if rollback else "Releasing"
    print(f"{action} {version} ({subject})")
    report("deploy.started", sha, f"{'Rollback' if rollback else 'Deploy'} of payflow-api {version} started", subject,
           rollback=rollback, version=version)
    try:
        print("  building image")
        build(sha, version)
        if not rollback:
            print("  running migrations")
            if compose("run", "--rm", "--no-deps", "payflow-migrate", version=version) != 0:
                raise RuntimeError("migrations failed; the running version was left in place")
        print("  rolling out payflow-api")
        if compose("up", "-d", "--no-deps", "payflow-api", version=version) != 0:
            raise RuntimeError("docker compose up failed")
        if not wait_for_version(version):
            raise RuntimeError(f"payflow-api did not report version {version} within 60 s")
    except RuntimeError as exc:
        print(f"  release failed: {exc}", file=sys.stderr)
        report("deploy.failed", sha, f"Deploy of payflow-api {version} failed", str(exc)[:1000],
               rollback=rollback, version=version)
        return 1
    title = f"Rolled back payflow-api to {version}" if rollback else f"Deployed payflow-api {version} to production"
    report("deploy.succeeded", sha, title, subject, rollback=rollback, version=version)
    print(f"  live: {version}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("commit", help="commit, branch or tag to release")
    parser.add_argument("--rollback", action="store_true", help="roll back to this commit: skip migrations")
    args = parser.parse_args()
    return deploy(args.commit, args.rollback)


if __name__ == "__main__":
    raise SystemExit(main())
