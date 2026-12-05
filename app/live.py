"""Live numbers for the leaderboard: what the platform is doing right now.

Kept in the app's memory (no warehouse, no extra writes): rolling timings over the
last minute, the update rate, and a short ticker of the latest updates. The page
polls /api/live once a second.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque


class Rolling:
    """Values of the last `window_s` seconds; median and count."""

    def __init__(self, window_s: float = 60.0, max_items: int = 5000) -> None:
        self._window = window_s
        self._items: deque[tuple[float, float]] = deque(maxlen=max_items)
        self._lock = threading.Lock()

    def add(self, value: float, now: float | None = None) -> None:
        with self._lock:
            self._items.append((time.monotonic() if now is None else now, value))

    def _recent(self, now: float) -> list[float]:
        cutoff = now - self._window
        while self._items and self._items[0][0] < cutoff:
            self._items.popleft()
        return [v for _, v in self._items]

    def median(self, now: float | None = None) -> float | None:
        with self._lock:
            values = self._recent(time.monotonic() if now is None else now)
        return statistics.median(values) if values else None

    def rate(self, per_s: float = 10.0, now: float | None = None) -> float:
        """Items per second over the last `per_s` seconds."""
        now = time.monotonic() if now is None else now
        with self._lock:
            n = sum(1 for t, _ in self._items if t >= now - per_s)
        return n / per_s


class LiveStats:
    TICKER = 14

    def __init__(self) -> None:
        self.phone_to_app_ms = Rolling()
        self.stand_lag_s = Rolling()  # how far the lakehouse stand trails the gateway, during a round
        self.updates = Rolling(window_s=60)
        self._ticker: deque[dict] = deque(maxlen=self.TICKER)
        self._lock = threading.Lock()

    def record_update(
        self, *, name: str, unit: str, steps: int, delta: int, source: str, phone_ms: float | None
    ) -> None:
        self.updates.add(1)
        if phone_ms is not None and source == "live_web" and 0 <= phone_ms < 60_000:
            self.phone_to_app_ms.add(phone_ms)
        with self._lock:
            self._ticker.appendleft(
                {
                    "name": name,
                    "unit": unit,
                    "steps": steps,
                    "delta": delta,
                    "source": source,
                    "ms": None if phone_ms is None else round(phone_ms),
                    "at_ms": int(time.time() * 1000),
                }
            )

    def snapshot(self) -> dict:
        with self._lock:
            ticker = list(self._ticker)
        med = self.phone_to_app_ms.median()
        lag = self.stand_lag_s.median()
        return {
            "updates_per_s": round(self.updates.rate(), 1),
            "phone_to_app_ms": None if med is None else round(med),
            "stand_lag_s": None if lag is None else round(lag, 1),
            "ticker": ticker,
        }
