"""PayFlow HTTP API.

    POST /payments  {"customer", "amount", "currency", "idempotency_key"}  -> 201 {"charge_id"}
    POST /refunds   {"idempotency_key"}                                     -> 201 {"refund_id"}
    GET  /health                                                            -> {"status", "version"}
    GET  /metrics                                                           -> Prometheus text format

Run with DATABASE_URL set: python -m payflow.api (listens on PORT, default 8080).
"""

import json
import logging
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg
from psycopg import errors

from . import logs
from .gateway import FakeGateway
from .service import PaymentService

VERSION = os.getenv("PAYFLOW_VERSION", "dev")
log = logging.getLogger("payflow-api")


class Metrics:
    """Counters in Prometheus text format; enough for error-rate alerts without a client library."""

    def __init__(self):
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple], int] = {}

    def inc(self, name: str, **labels) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + 1

    def render(self) -> str:
        lines = ["# TYPE payflow_build_info gauge", f'payflow_build_info{{version="{VERSION}"}} 1']
        with self._lock:
            items = sorted(self._counters.items())
        typed = set()
        for (name, labels), value in items:
            if name not in typed:
                lines.append(f"# TYPE {name} counter")
                typed.add(name)
            text = ",".join(f'{key}="{val}"' for key, val in labels)
            lines.append(f"{name}{{{text}}} {value}")
        return "\n".join(lines) + "\n"


class App:
    def __init__(self, db, gateway: FakeGateway | None = None):
        self.db = db
        self.gateway = gateway or FakeGateway()
        self.service = PaymentService(self.gateway)
        self.metrics = Metrics()

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict | str]:
        route = path.split("?")[0]
        try:
            status, payload = self._route(method, route, body)
        except (errors.LockNotAvailable, errors.QueryCanceled) as exc:
            self.metrics.inc("payflow_db_errors_total", kind="lock_timeout")
            log.error(f"database lock timeout in {method} {route}: {exc.diag.message_primary}",
                      extra=logs.fields(route=route))
            status, payload = 503, {"error": "database busy, retry shortly"}
        except psycopg.OperationalError as exc:
            self.metrics.inc("payflow_db_errors_total", kind="unavailable")
            log.error(f"database unavailable in {method} {route}: {exc}", extra=logs.fields(route=route))
            status, payload = 503, {"error": "database unavailable"}
        except Exception as exc:  # noqa: BLE001 - every unexpected error is logged with its stack trace
            log.exception(f"unhandled error in {method} {route}: {type(exc).__name__}: {exc}",
                          extra=logs.fields(route=route))
            status, payload = 500, {"error": "internal error"}
        if route != "/metrics":
            self.metrics.inc("payflow_http_requests_total", method=method, route=route, status=str(status))
        return status, payload

    def _route(self, method: str, route: str, body: dict) -> tuple[int, dict | str]:
        if method == "GET" and route == "/health":
            return 200, {"status": "ok", "version": VERSION}
        if method == "GET" and route == "/metrics":
            return 200, self.metrics.render()
        if method == "POST" and route == "/payments":
            return self.create_payment(body)
        if method == "POST" and route == "/refunds":
            return self.create_refund(body)
        return 404, {"error": "not found"}

    def create_payment(self, body: dict) -> tuple[int, dict]:
        key, customer = str(body.get("idempotency_key") or ""), str(body.get("customer") or "")
        amount, currency = body.get("amount"), str(body.get("currency") or "INR").upper()
        if not key or not customer or not isinstance(amount, int) or amount <= 0:
            return 400, {"error": "idempotency_key, customer and a positive integer amount are required"}
        existing = self.db.find_payment(key)
        if existing:
            return 200, {"charge_id": existing["charge_id"], "replayed": True}
        try:
            charge_id = self.service.process_payment(amount, key, currency=currency)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        self.db.save_payment(key, customer, amount, currency, charge_id)
        self.metrics.inc("payflow_payments_total", currency=currency)
        return 201, {"charge_id": charge_id}

    def create_refund(self, body: dict) -> tuple[int, dict]:
        payment = self.db.find_payment(str(body.get("idempotency_key") or ""))
        if payment is None:
            return 404, {"error": "payment not found"}
        remaining = payment["amount"] - self.db.refunded_amount(payment["id"])
        if remaining <= 0:
            return 409, {"error": "payment already fully refunded"}
        refund_id = self.gateway.refund(payment["charge_id"], remaining)
        self.db.save_refund(payment["id"], remaining, refund_id)
        return 201, {"refund_id": refund_id}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self, method: str) -> None:
            body: dict = {}
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                try:
                    body = json.loads(self.rfile.read(length))
                except json.JSONDecodeError:
                    body = {}
            status, payload = app.handle(method, self.path, body if isinstance(body, dict) else {})
            text = payload if isinstance(payload, str) else json.dumps(payload)
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4" if isinstance(payload, str) else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            self._serve("GET")

        def do_POST(self):  # noqa: N802
            self._serve("POST")

        def log_message(self, *args):  # access logs would drown the errors; Prometheus counts requests
            pass

    return Handler


def main() -> None:
    logs.setup("payflow-api")
    from .db import Database

    db = Database(os.environ["DATABASE_URL"])
    app = App(db)
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), make_handler(app))
    server.daemon_threads = True

    def stop(*_):  # close database connections cleanly so Postgres does not log dropped clients
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info(f"payflow-api {VERSION} listening on port {server.server_address[1]}", extra=logs.fields(version=VERSION))
    server.serve_forever()
    db.close()
    log.info(f"payflow-api {VERSION} stopped", extra=logs.fields(version=VERSION))


if __name__ == "__main__":
    main()
