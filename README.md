# PayFlow

PayFlow is a small payments service: it charges customers through a payment gateway,
exactly once per idempotency key, and supports refunds, order totals and short-lived
API tokens for the operations dashboard. Payments are stored in PostgreSQL and served
over a small HTTP API.

This repository is a demonstration project for **AEIP (AI Engineering Intelligence
Platform)**. Its history deliberately contains CI failures of different kinds, and its
production-like stack produces real logs, metrics, alerts and deploys, so AEIP's
failure analysis, incident analysis, risk scoring and repository Q&A can be shown on real data.

## Layout

- `src/payflow/api.py` – HTTP API, metrics and JSON logs
- `src/payflow/service.py` – payment processing with idempotency and retries
- `src/payflow/db.py` – PostgreSQL storage
- `src/payflow/migrate.py` and `migrations/` – schema migrations
- `src/payflow/gateway.py` – in-memory payment gateway
- `src/payflow/refunds.py` – refunds against existing charges
- `src/payflow/orders.py` – order totals
- `src/payflow/auth.py` – dashboard API tokens
- `scripts/deploy.py` – staging deployment step used by CI
- `docker-compose.yml` and `ops/` – local production stack: PostgreSQL, Grafana Alloy, Loki,
  Prometheus, Alertmanager and Grafana, plus release, traffic and incident scripts
- `docs/` – runbook, architecture and operations notes

Operational procedures live in [docs/runbook.md](docs/runbook.md); the local production stack
is described in [docs/operations.md](docs/operations.md).

## Development

```bash
pip install -r requirements-dev.txt
pytest                      # database tests run when DATABASE_URL is set
docker compose up -d        # the full stack
```
