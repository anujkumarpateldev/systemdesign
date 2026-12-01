"""Stability patterns from Topic 03 (Availability), kept small enough to read in one go.

- CircuitBreaker: stop calling a sick dependency, then probe it (Release It!, Nygard).
- backoff_delays / retry: exponential backoff with "full jitter" (AWS Builders' Library).
- StaleCache: a tiny LRU used only when the database is unavailable (graceful degradation).
"""
from __future__ import annotations

import logging
import random
import threading
import time
from collections import OrderedDict
from typing import Callable, Iterator, Optional, Tuple, Type, TypeVar

log = logging.getLogger("snip.resilience")
T = TypeVar("T")


class CircuitOpenError(Exception):
    """Raised instead of calling the dependency while the breaker is open."""


class CircuitBreaker:
    """Closed -> (N consecutive failures) -> Open -> (cool-down) -> Half-open -> Closed or Open.

    In half-open, exactly one trial call is let through. Others fail fast until it finishes.
    """

    CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        reset_timeout: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._state = self.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        with self._lock:
            self._maybe_half_open()
            return self._state

    def _maybe_half_open(self) -> None:
        if self._state == self.OPEN and self._clock() - self._opened_at >= self.reset_timeout:
            self._transition(self.HALF_OPEN)

    def _transition(self, new: str) -> None:
        if new != self._state:
            log.warning("circuit %s: %s -> %s", self.name, self._state, new)
            self._state = new
        if new == self.OPEN:
            self._opened_at = self._clock()
        self._trial_in_flight = False

    def _before_call(self) -> None:
        with self._lock:
            self._maybe_half_open()
            if self._state == self.OPEN:
                raise CircuitOpenError(self.name)
            if self._state == self.HALF_OPEN:
                if self._trial_in_flight:
                    raise CircuitOpenError(self.name)
                self._trial_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            if self._state != self.CLOSED:
                self._transition(self.CLOSED)

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == self.HALF_OPEN or self._failures >= self.failure_threshold:
                self._transition(self.OPEN)

    def call(self, fn: Callable[[], T], failure_types: Tuple[Type[BaseException], ...]) -> T:
        """Run fn through the breaker. Only `failure_types` count as dependency failures;
        anything else (e.g. a unique-constraint violation) means the dependency answered."""
        self._before_call()
        try:
            result = fn()
        except failure_types:
            self.record_failure()
            raise
        except BaseException:
            self.record_success()
            raise
        self.record_success()
        return result


def backoff_delays(
    attempts: int, base: float = 0.05, cap: float = 1.0, rng: Optional[random.Random] = None
) -> Iterator[float]:
    """Full jitter: sleep = random(0, min(cap, base * 2**attempt)).

    Yields attempts-1 delays (no sleep after the last attempt). Jitter spreads retries out,
    so clients that failed together don't retry together (thundering herd)."""
    rng = rng or random.Random()
    for attempt in range(attempts - 1):
        yield rng.uniform(0, min(cap, base * (2 ** attempt)))


def retry(
    fn: Callable[[], T],
    retry_on: Tuple[Type[BaseException], ...],
    attempts: int = 3,
    base: float = 0.05,
    cap: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Retry fn on `retry_on` errors. Use ONLY for idempotent operations."""
    delays = backoff_delays(attempts, base, cap)
    while True:
        try:
            return fn()
        except retry_on:
            delay = next(delays, None)
            if delay is None:
                raise
            sleep(delay)


class StaleCache:
    """Thread-safe LRU of last-known-good values, read only when the source is failing."""

    def __init__(self, max_size: int = 10_000):
        self.max_size = max_size
        self._data: "OrderedDict[str, str]" = OrderedDict()
        self._lock = threading.Lock()

    def put(self, key: str, value: str) -> None:
        if self.max_size <= 0:
            return
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            return self._data.get(key)
