"""The in-process rate limiter keeps its memory bounded (R5)."""
from app.core.ratelimit import SlidingWindow


def test_memory_stays_bounded_after_100000_distinct_keys():
    lim = SlidingWindow()                                      # the default cap
    for i in range(100_000):
        lim.record(f"login:email:user{i}@example.com", 900)
    assert len(lim) <= 50_000
    small = SlidingWindow(max_keys=1_000)
    for i in range(100_000):
        small.record(f"k{i}", 900)
    assert len(small) == 1_000
    assert small.count("k99999", 900) == 1                     # the most recent keys are kept
    assert small.count("k0", 900) == 0                         # the least recently used are dropped


def test_expired_keys_are_removed():
    now = [1000.0]
    lim = SlidingWindow(sweep_every=60, clock=lambda: now[0])
    for i in range(1000):
        lim.record(f"k{i}", 900)
    lim.record("hourly", 3600)
    assert len(lim) == 1001 and lim.count("k5", 900) == 1
    now[0] += 901
    assert lim.count("k5", 900) == 0 and len(lim) == 1000      # reading an expired key removes it
    lim.record("new", 900)                                     # the periodic sweep removes the rest
    assert len(lim) == 2 and lim.count("hourly", 3600) == 1


def test_counts_clear_and_reset_still_work():
    now = [0.0]
    lim = SlidingWindow(clock=lambda: now[0])
    for _ in range(3):
        lim.record("a", 10)
        now[0] += 4
    assert lim.count("a", 10) == 2                             # the first one left the 10 s window
    lim.clear("a")
    assert lim.count("a", 10) == 0
    lim.record("b", 10)
    lim.reset()
    assert len(lim) == 0
