"""PostgreSQL integration tests. They run only when DATABASE_URL points at a database (CI's database job)."""

import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL (PostgreSQL)")


@pytest.fixture(scope="module")
def db():
    from payflow.db import Database
    from payflow.migrate import migrate

    assert migrate(os.environ["DATABASE_URL"]) == 0
    database = Database(os.environ["DATABASE_URL"], size=2)
    yield database
    database.close()


def test_saves_and_finds_a_payment(db):
    key = f"test-{uuid.uuid4()}"
    payment_id = db.save_payment(key, "c-1", 50_000, "INR", "ch_1")
    assert db.find_payment(key) == {"id": payment_id, "charge_id": "ch_1", "amount": 50_000, "currency": "INR"}
    with db.connection() as conn:
        assert conn.execute("SELECT fee_paise FROM payments WHERE id = %s", (payment_id,)).fetchone() == (1_300,)


def test_idempotency_key_is_unique(db):
    import psycopg

    key = f"test-{uuid.uuid4()}"
    db.save_payment(key, "c-1", 100, "INR", "ch_1")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.save_payment(key, "c-1", 100, "INR", "ch_2")


def test_refunds_add_up(db):
    payment_id = db.save_payment(f"test-{uuid.uuid4()}", "c-1", 1_000, "INR", "ch_1")
    db.save_refund(payment_id, 400, "re_1")
    db.save_refund(payment_id, 600, "re_2")
    assert db.refunded_amount(payment_id) == 1_000


def test_migrations_are_applied_once(db):
    from payflow.migrate import migrate

    assert migrate(os.environ["DATABASE_URL"]) == 0
