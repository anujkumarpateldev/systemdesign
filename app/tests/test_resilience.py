import random

import pytest

from snip.resilience import CircuitBreaker, CircuitOpenError, StaleCache, backoff_delays, retry


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Boom(Exception):
    pass


def fail():
    raise Boom()


def test_breaker_opens_after_threshold_and_fails_fast():
    clock = FakeClock()
    cb = CircuitBreaker("db", failure_threshold=3, reset_timeout=5, clock=clock)
    for _ in range(3):
        with pytest.raises(Boom):
            cb.call(fail, failure_types=(Boom,))
    assert cb.state == "open"
    calls = []
    with pytest.raises(CircuitOpenError):
        cb.call(lambda: calls.append(1), failure_types=(Boom,))
    assert calls == []  # the dependency was not touched


def test_breaker_half_open_then_closes_on_success():
    clock = FakeClock()
    cb = CircuitBreaker("db", failure_threshold=1, reset_timeout=5, clock=clock)
    with pytest.raises(Boom):
        cb.call(fail, failure_types=(Boom,))
    clock.t = 5
    assert cb.state == "half_open"
    assert cb.call(lambda: "ok", failure_types=(Boom,)) == "ok"
    assert cb.state == "closed"


def test_breaker_half_open_failure_reopens():
    clock = FakeClock()
    cb = CircuitBreaker("db", failure_threshold=1, reset_timeout=5, clock=clock)
    with pytest.raises(Boom):
        cb.call(fail, failure_types=(Boom,))
    clock.t = 5
    with pytest.raises(Boom):
        cb.call(fail, failure_types=(Boom,))
    assert cb.state == "open"


def test_non_dependency_errors_do_not_trip_breaker():
    cb = CircuitBreaker("db", failure_threshold=1)
    with pytest.raises(ValueError):
        cb.call(lambda: (_ for _ in ()).throw(ValueError()), failure_types=(Boom,))
    assert cb.state == "closed"


def test_full_jitter_delays_are_bounded():
    delays = list(backoff_delays(6, base=0.1, cap=1.0, rng=random.Random(1)))
    assert len(delays) == 5
    for attempt, d in enumerate(delays):
        assert 0 <= d <= min(1.0, 0.1 * 2 ** attempt)


def test_retry_gives_up_after_attempts():
    calls, slept = [], []
    with pytest.raises(Boom):
        retry(lambda: calls.append(1) or fail(), retry_on=(Boom,), attempts=3, sleep=slept.append)
    assert len(calls) == 3 and len(slept) == 2


def test_stale_cache_evicts_least_recently_used():
    c = StaleCache(max_size=2)
    c.put("a", "1"); c.put("b", "2"); c.get("a"); c.put("a", "1"); c.put("c", "3")
    assert c.get("b") is None and c.get("a") == "1" and c.get("c") == "3"
    off = StaleCache(max_size=0)
    off.put("x", "y")
    assert off.get("x") is None
