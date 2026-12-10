"""Gateway fees, in the payment's minor unit: 2% of the amount plus a fixed 300."""

PERCENT = 2
FIXED = 300


def gateway_fee(amount: int) -> int:
    return amount * PERCENT // 100 + FIXED
