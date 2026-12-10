"""The HTTP API's request handling, with an in-memory stand-in for PostgreSQL."""

import psycopg.errors

from payflow.api import App


class MemoryDb:
    def __init__(self):
        self.payments, self.refunds = {}, []

    def find_payment(self, key):
        return self.payments.get(key)

    def save_payment(self, key, customer, amount, currency, charge_id):
        self.payments[key] = {"id": len(self.payments) + 1, "charge_id": charge_id, "amount": amount, "currency": currency}
        return self.payments[key]["id"]

    def refunded_amount(self, payment_id):
        return sum(amount for pid, amount, _ in self.refunds if pid == payment_id)

    def save_refund(self, payment_id, amount, refund_id):
        self.refunds.append((payment_id, amount, refund_id))


def pay(app, key="order-1", amount=50_000, currency="INR"):
    return app.handle("POST", "/payments", {"idempotency_key": key, "customer": "c-1", "amount": amount, "currency": currency})


def test_creates_a_payment_once_per_key():
    app = App(MemoryDb())
    assert pay(app) == (201, {"charge_id": "ch_1"})
    assert pay(app) == (200, {"charge_id": "ch_1", "replayed": True})
    assert len(app.gateway.charges) == 1


def test_validates_the_request():
    app = App(MemoryDb())
    assert pay(app, amount=0)[0] == 400
    assert pay(app, currency="XYZ")[0] == 400
    assert app.handle("GET", "/nowhere", {})[0] == 404


def test_refunds_the_remaining_amount_once():
    app = App(MemoryDb())
    pay(app)
    assert app.handle("POST", "/refunds", {"idempotency_key": "order-1"})[0] == 201
    assert app.handle("POST", "/refunds", {"idempotency_key": "order-1"})[0] == 409
    assert app.handle("POST", "/refunds", {"idempotency_key": "missing"})[0] == 404


class LockedDb(MemoryDb):
    def find_payment(self, key):
        raise psycopg.errors.LockNotAvailable("canceling statement due to lock timeout")


def test_lock_timeouts_return_503_and_are_counted():
    app = App(LockedDb())
    assert pay(app)[0] == 503
    metrics = app.handle("GET", "/metrics", {})[1]
    assert 'payflow_db_errors_total{kind="lock_timeout"} 1' in metrics
    assert 'payflow_http_requests_total{method="POST",route="/payments",status="503"} 1' in metrics


def test_unexpected_errors_return_500():
    class BrokenDb(MemoryDb):
        def find_payment(self, key):
            raise RuntimeError("boom")

    assert pay(App(BrokenDb()))[0] == 500
