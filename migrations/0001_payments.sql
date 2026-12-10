CREATE TABLE payments (
    id              bigserial PRIMARY KEY,
    idempotency_key text        NOT NULL UNIQUE,
    customer        text        NOT NULL,
    amount_paise    bigint      NOT NULL CHECK (amount_paise > 0),
    currency        char(3)     NOT NULL DEFAULT 'INR',
    charge_id       text        NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE refunds (
    id           bigserial PRIMARY KEY,
    payment_id   bigint      NOT NULL REFERENCES payments (id),
    amount_paise bigint      NOT NULL CHECK (amount_paise > 0),
    refund_id    text        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX refunds_payment_id ON refunds (payment_id);
