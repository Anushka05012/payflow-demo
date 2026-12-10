# Running PayFlow like production

`docker-compose.yml` runs PayFlow with the tools a team usually has around a service. Each tool keeps its
own record of what happened, and AEIP reads all of them.

| Tool | What it records | How AEIP gets it |
|---|---|---|
| GitHub Actions | tests, migrations against PostgreSQL, staging deploy, for every commit | read with the repository analysis |
| `ops/deploy.py` | which commit went live, when, and rollbacks | sends `deploy.*` events to `/api/events` |
| PostgreSQL 16 | lock waits, lock timeouts, slow statements, errors | Alloy ships them to Loki; AEIP pulls Loki |
| payflow-api | JSON error logs with stack traces | Alloy ships them to Loki; AEIP pulls Loki |
| Prometheus | request and error counters, alert rules (`ops/prometheus/alerts.yml`) | through Alertmanager |
| Alertmanager | firing and resolved alerts | webhook to `/api/events/alertmanager` |
| Grafana | logs and metrics in one UI, for people | not needed by AEIP |

## Ports (all bound to localhost)

| Service | URL |
|---|---|
| PayFlow API | http://localhost:8080/health |
| Grafana | http://localhost:3300 (Explore → Loki: `{service=~"payflow-.+"}`) |
| Prometheus | http://localhost:9090/alerts |
| Alertmanager | http://localhost:9093 |
| Loki | http://localhost:3110 |
| PostgreSQL | localhost:5433, user `payflow`, password `payflow-local-only` |

## Releasing

```bash
python ops/deploy.py <commit>              # build from the commit, migrate, roll out, report to AEIP
python ops/deploy.py <commit> --rollback   # roll back without migrations
python ops/traffic.py                      # customer traffic until Ctrl+C
```

The image is built from `git archive <commit>`, so uncommitted changes are never released.

## The incident story

`python ops/scenario.py all` runs the whole story in about 70 minutes (or run the steps one at a time):

1. **setup**: starts the stack, releases the baseline and adds 4 million historical payments.
2. **db-incident**: releases *Record gateway fees on every payment*. Its migration adds a column and
   backfills every row inside one transaction. That holds an exclusive lock on `payments` for about a minute,
   so requests time out on the lock: PostgreSQL logs `canceling statement due to lock timeout`, the API
   returns 503, and both alerts fire. The errors stop when the migration finishes. CI could not catch this:
   its database is empty, so the same migration takes milliseconds there.
3. A 50-minute quiet gap, so the two incidents stay separate.
4. **deploy-incident**: releases *Settle every payment in INR*. CI is green, but the exchange-rate table
   has no GBP or SGD, so about 20% of payments fail with `KeyError` in `src/payflow/service.py`. The payment
   error alert fires, and after 7 minutes the release is rolled back. The errors stop.

`python ops/scenario.py reset` deletes the stack's data, for a clean run.

## Connecting AEIP

- **Alertmanager**: already configured in `ops/alertmanager/alertmanager.yml` to post to
  `http://host.docker.internal:8001`. Change the URL if AEIP's API runs on another port.
- **Deploys**: `ops/deploy.py` posts to `AEIP_API_URL` (default `http://localhost:8001`).
- **Loki**: in AEIP, Integrations → Grafana Loki → Connect with
  base URL `http://host.docker.internal:3110` if AEIP runs in Docker, or `http://localhost:3110` if not.
  Use the query `{service=~"payflow-.+"}`. The `aeip_source` label tells AEIP which lines are database logs.
