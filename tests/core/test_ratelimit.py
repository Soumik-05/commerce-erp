"""The rate limiter: its memory stays bounded (R5), and an attempt is checked and counted in one atomic step, every
limit at once or none, so requests that arrive together cannot all pass the check before any of them is counted
(R22). Routers go through ratelimit.attempt(), which takes back what succeeded."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from app.core import ratelimit
from app.core.ratelimit import SlidingWindow


@pytest.fixture
def lim():
    """A fresh in-process limiter as the app's current one, for this test."""
    before, new = ratelimit.current(), SlidingWindow()
    ratelimit.use(new)
    yield new
    ratelimit.use(before)


def test_memory_stays_bounded_after_100000_distinct_keys():
    lim = SlidingWindow()                                      # the default cap
    for i in range(100_000):
        assert lim.acquire({f"login:email:user{i}@example.com": 50}, 900) is not None
    assert len(lim) <= 50_000
    small = SlidingWindow(max_keys=1_000)
    for i in range(100_000):
        small.acquire({f"k{i}": 5}, 900)
    assert len(small) == 1_000
    assert small.count("k99999", 900) == 1                     # the most recent keys are kept
    assert small.count("k0", 900) == 0                         # the least recently used are dropped


def test_expired_keys_are_removed():
    now = [1000.0]
    lim = SlidingWindow(sweep_every=60, clock=lambda: now[0])
    for i in range(1000):
        lim.acquire({f"k{i}": 5}, 900)
    lim.acquire({"hourly": 5}, 3600)
    assert len(lim) == 1001 and lim.count("k5", 900) == 1
    now[0] += 901
    assert lim.count("k5", 900) == 0 and len(lim) == 1000      # reading an expired key removes it
    lim.acquire({"new": 5}, 900)                               # the periodic sweep removes the rest
    assert len(lim) == 2 and lim.count("hourly", 3600) == 1


def test_an_attempt_counts_until_the_limit_then_is_refused_without_being_counted():
    now = [0.0]
    lim = SlidingWindow(clock=lambda: now[0])
    got = [lim.acquire({"a": 3}, 10) for _ in range(5)]
    assert [g is not None for g in got] == [True, True, True, False, False]
    assert lim.count("a", 10) == 3
    now[0] += 10.5                                             # the window moved past them
    assert lim.acquire({"a": 3}, 10) is not None and lim.count("a", 10) == 1


def test_several_limits_are_all_or_nothing():
    lim = SlidingWindow()
    lim.acquire({"a": 2}, 60), lim.acquire({"a": 2}, 60)
    assert lim.acquire({"a": 2, "b": 5}, 60) is None           # a is full ...
    assert lim.count("b", 60) == 0                             # ... so b was not counted either
    assert lim.acquire({"b": 5, "c": 5}, 60) is not None
    assert (lim.count("b", 60), lim.count("c", 60)) == (1, 1)


def test_release_takes_back_exactly_that_attempt_once():
    lim = SlidingWindow()
    first, _ = lim.acquire({"a": 2, "b": 9}, 60), lim.acquire({"a": 2}, 60)
    assert lim.acquire({"a": 2}, 60) is None
    lim.release(first)
    assert (lim.count("a", 60), lim.count("b", 60)) == (1, 0)
    lim.release(first)                                         # again: the other attempt stays
    assert lim.count("a", 60) == 1
    assert lim.acquire({"a": 2}, 60) is not None


def test_clear_and_reset():
    lim = SlidingWindow()
    lim.acquire({"a": 5}, 10), lim.acquire({"b": 5}, 10)
    lim.clear("a")
    assert (lim.count("a", 10), lim.count("b", 10)) == (0, 1)
    lim.reset()
    assert len(lim) == 0


def test_a_burst_from_50_threads_gets_exactly_the_limit():
    lim, start = SlidingWindow(), threading.Barrier(50)

    def one(_):
        start.wait()
        return lim.acquire({"login:email-ip:x": 5, "login:ip:y": 20}, 900)
    with ThreadPoolExecutor(50) as pool:
        got = list(pool.map(one, range(50)))
    assert sum(g is not None for g in got) == 5
    assert (lim.count("login:email-ip:x", 900), lim.count("login:ip:y", 900)) == (5, 5)


def test_attempt_refuses_with_429_and_counts_nothing_more(lim):
    for _ in range(2):
        with pytest.raises(HTTPException):
            with ratelimit.attempt({"k": 2}, 60, "Too many") as a:
                a.fail()
                raise HTTPException(401, "wrong")
    with pytest.raises(HTTPException) as e:
        with ratelimit.attempt({"k": 2}, 60, "Too many"):
            pytest.fail("the block must not run")
    assert (e.value.status_code, e.value.detail) == (429, "Too many")
    assert lim.count("k", 60) == 2


def test_attempt_keeps_failures_and_every_attempt_when_asked_and_takes_back_the_rest(lim):
    with ratelimit.attempt({"ok": 5}, 60, "x"):
        pass                                                   # it succeeded
    with pytest.raises(RuntimeError):
        with ratelimit.attempt({"crash": 5}, 60, "x"):
            raise RuntimeError("neither a success nor a wrong guess")
    with ratelimit.attempt({"every": 5}, 60, "x", every=True):
        pass                                                   # signup, reset requests: every attempt counts
    with pytest.raises(HTTPException):
        with ratelimit.attempt({"wrong": 5}, 60, "x") as a:
            a.fail()
            raise HTTPException(401, "wrong")
    assert [lim.count(k, 60) for k in ("ok", "crash", "every", "wrong")] == [0, 0, 1, 1]
    lim.acquire({"pair": 5}, 60)
    ratelimit.clear("pair")
    assert lim.count("pair", 60) == 0
