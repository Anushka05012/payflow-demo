"""Customer traffic for the local PayFlow API: payments in several currencies, a few retries and refunds.

    python ops/traffic.py                    4 requests a second until Ctrl+C
    python ops/traffic.py --rate 8 --minutes 5
"""

from __future__ import annotations

import argparse
import json
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

API_URL = "http://localhost:8080"
CURRENCIES = ["INR"] * 60 + ["USD"] * 15 + ["EUR"] * 5 + ["GBP"] * 12 + ["SGD"] * 8


class Traffic:
    def __init__(self, rate: float = 4.0, base: str = API_URL):
        self.rate, self.base = rate, base
        self.counts: Counter = Counter()
        self._keys: list[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _post(self, path: str, body: dict) -> str:
        request = urllib.request.Request(f"{self.base}{path}", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return f"{response.status // 100}xx"
        except urllib.error.HTTPError as exc:
            return f"{exc.code // 100}xx"
        except (urllib.error.URLError, OSError):
            return "unreachable"

    def _one(self) -> None:
        roll = random.random()
        with self._lock:
            known = list(self._keys[-500:])
        if roll < 0.12 and known:
            route, outcome = "refund", self._post("/refunds", {"idempotency_key": random.choice(known)})
        elif roll < 0.17 and known:
            route, outcome = "retry", self._post("/payments", {"idempotency_key": random.choice(known),
                                                               "customer": "c-retry", "amount": 50_000})
        else:
            key = f"ord-{uuid.uuid4().hex[:12]}"
            body = {"idempotency_key": key, "customer": f"c-{random.randint(1, 5000)}",
                    "amount": random.randint(500, 250_000), "currency": random.choice(CURRENCIES)}
            route, outcome = "payment", self._post("/payments", body)
            if outcome == "2xx":
                with self._lock:
                    self._keys.append(key)
        with self._lock:
            self.counts[f"{route} {outcome}"] += 1

    def _run(self) -> None:
        with ThreadPoolExecutor(max_workers=32) as pool:
            next_at = time.monotonic()
            while not self._stop.is_set():
                pool.submit(self._one)
                next_at += random.expovariate(self.rate)
                self._stop.wait(max(0.0, next_at - time.monotonic()))

    def start(self) -> "Traffic":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)

    def summary(self, reset: bool = True) -> str:
        with self._lock:
            text = ", ".join(f"{key} {value}" for key, value in sorted(self.counts.items())) or "no requests yet"
            if reset:
                self.counts.clear()
        return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rate", type=float, default=4.0, help="requests per second")
    parser.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = until Ctrl+C)")
    args = parser.parse_args()
    traffic = Traffic(args.rate).start()
    end = time.monotonic() + args.minutes * 60 if args.minutes else None
    try:
        while end is None or time.monotonic() < end:
            time.sleep(30)
            print(f"{time.strftime('%H:%M:%S')}  {traffic.summary()}", flush=True)
    except KeyboardInterrupt:
        pass
    traffic.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
