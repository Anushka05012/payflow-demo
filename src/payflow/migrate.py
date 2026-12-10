"""Apply the SQL files in migrations/ in name order, each once and in its own transaction.

    python -m payflow.migrate            apply pending migrations
    python -m payflow.migrate --status   list applied and pending migrations

DATABASE_URL names the database. Progress is logged as JSON lines ("migration started: <name>",
"migration finished: <name>"), so the log pipeline shows exactly when the schema changed.
"""

import logging
import os
import sys
import time
from pathlib import Path

import psycopg

from . import logs

MIGRATIONS = Path(os.getenv("PAYFLOW_MIGRATIONS", Path(__file__).resolve().parents[2] / "migrations"))


def pending(conn: psycopg.Connection, directory: Path) -> tuple[list[str], list[Path]]:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                 "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    applied = [row[0] for row in conn.execute("SELECT name FROM schema_migrations ORDER BY name")]
    return applied, [path for path in sorted(directory.glob("*.sql")) if path.stem not in applied]


def migrate(url: str, directory: Path = MIGRATIONS, log: logging.Logger | None = None) -> int:
    log = log or logging.getLogger("payflow-migrate")
    with psycopg.connect(url, autocommit=True, application_name="payflow-migrate") as conn:
        try:  # this runner logs each migration's duration; Postgres would repeat the whole SQL text line by line
            conn.execute("SET log_min_duration_statement = -1")
        except psycopg.errors.InsufficientPrivilege:
            pass
        _, todo = pending(conn, directory)
        if not todo:
            log.info("migrations: nothing to apply")
        for path in todo:
            name = f"migrations/{path.name}"
            log.info(f"migration started: {path.stem}", extra=logs.fields(file=name))
            started = time.monotonic()
            try:
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.stem,))
            except psycopg.Error as exc:
                reason = (exc.diag.message_primary or str(exc)).strip()
                hint = f" (hint: {exc.diag.message_hint})" if exc.diag.message_hint else ""
                log.error(f"migration failed: {path.stem}: {reason}{hint}", extra=logs.fields(file=name))
                if os.getenv("GITHUB_ACTIONS"):
                    print(f"::error file={name},title=Migration failed::{reason}{hint}", flush=True)
                return 1
            seconds = time.monotonic() - started
            log.info(f"migration finished: {path.stem} in {seconds:.1f}s",
                     extra=logs.fields(file=name, duration_s=round(seconds, 2)))
    return 0


def status(url: str, directory: Path = MIGRATIONS) -> int:
    with psycopg.connect(url, autocommit=True) as conn:
        applied, todo = pending(conn, directory)
    for name in applied:
        print(f"applied  {name}")
    for path in todo:
        print(f"pending  {path.stem}")
    return 0


def main(argv: list[str]) -> int:
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("Set DATABASE_URL, e.g. postgresql://payflow:payflow@localhost:5433/payflow", file=sys.stderr)
        return 2
    if "--status" in argv:
        return status(url)
    code = migrate(url, log=logs.setup("payflow-migrate"))
    time.sleep(float(os.getenv("PAYFLOW_LOG_FLUSH_SECONDS", "0")))  # let a log shipper read the last lines
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
