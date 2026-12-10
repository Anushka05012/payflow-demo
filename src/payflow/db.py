"""PostgreSQL storage for payments and refunds."""

import contextlib
import os
import queue

import psycopg

from .fees import gateway_fee

LOCK_TIMEOUT = os.getenv("PAYFLOW_DB_LOCK_TIMEOUT", "2s")
STATEMENT_TIMEOUT = os.getenv("PAYFLOW_DB_STATEMENT_TIMEOUT", "10s")


class Database:
    """A small fixed-size connection pool. Statements give up after LOCK_TIMEOUT waiting for a lock,
    so a long migration fails requests quickly instead of piling them up."""

    def __init__(self, url: str, size: int = 10):
        self.url = url
        self._pool: queue.Queue = queue.Queue()
        for _ in range(size):
            self._pool.put(self._connect())

    def _connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self.url, autocommit=True, application_name="payflow-api")
        conn.execute("SELECT set_config('lock_timeout', %s, false), set_config('statement_timeout', %s, false)",
                     (LOCK_TIMEOUT, STATEMENT_TIMEOUT))
        return conn

    @contextlib.contextmanager
    def connection(self):
        conn = self._pool.get(timeout=10)
        try:
            if conn.closed or conn.broken:
                conn = self._connect()
            yield conn
        finally:
            self._pool.put(conn)

    def close(self) -> None:
        while not self._pool.empty():
            self._pool.get_nowait().close()

    def find_payment(self, idempotency_key: str) -> dict | None:
        with self.connection() as conn:
            row = conn.execute("SELECT id, charge_id, amount_paise, currency FROM payments WHERE idempotency_key = %s",
                               (idempotency_key,)).fetchone()
        if row is None:
            return None
        return {"id": row[0], "charge_id": row[1], "amount": row[2], "currency": row[3]}

    def save_payment(self, idempotency_key: str, customer: str, amount: int, currency: str, charge_id: str) -> int:
        with self.connection() as conn:
            row = conn.execute(
                "INSERT INTO payments (idempotency_key, customer, amount_paise, currency, charge_id, fee_paise) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (idempotency_key, customer, amount, currency, charge_id, gateway_fee(amount))).fetchone()
        return row[0]

    def refunded_amount(self, payment_id: int) -> int:
        with self.connection() as conn:
            row = conn.execute("SELECT coalesce(sum(amount_paise), 0) FROM refunds WHERE payment_id = %s",
                               (payment_id,)).fetchone()
        return int(row[0])

    def save_refund(self, payment_id: int, amount: int, refund_id: str) -> None:
        with self.connection() as conn:
            conn.execute("INSERT INTO refunds (payment_id, amount_paise, refund_id) VALUES (%s, %s, %s)",
                         (payment_id, amount, refund_id))
