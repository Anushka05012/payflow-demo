"""Charges customers exactly once per idempotency key."""

from .gateway import FakeGateway, GatewayError

MAX_ATTEMPTS = 3
SUPPORTED_CURRENCIES = {"INR", "USD", "EUR", "GBP", "SGD"}
# The gateway settles in INR. Rates are refreshed daily by the treasury job.
FX_TO_INR = {"INR": 1.0, "USD": 84.1, "EUR": 91.3}


def settlement_amount(amount: int, currency: str) -> int:
    """The amount in paise that the gateway charges for `amount` in `currency`'s minor unit."""
    return round(amount * FX_TO_INR[currency])


class PaymentService:
    def __init__(self, gateway: FakeGateway):
        self.gateway = gateway
        self._processed: dict[str, str] = {}

    def process_payment(self, amount: int, idempotency_key: str, currency: str = "INR") -> str:
        if amount <= 0:
            raise ValueError("amount must be positive")
        if currency not in SUPPORTED_CURRENCIES:
            raise ValueError(f"unsupported currency {currency}")
        previous = self._processed.get(idempotency_key)
        if previous:
            return previous
        charge_id = self._charge_with_retry(settlement_amount(amount, currency), idempotency_key)
        self._processed[idempotency_key] = charge_id
        return charge_id

    def _charge_with_retry(self, amount: int, reference: str) -> str:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return self.gateway.charge(amount, reference)
            except GatewayError:
                if attempt == MAX_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")
