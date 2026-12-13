"""The rate limiter: its memory stays bounded (R5), and an attempt is checked and counted in one atomic step, every
limit at once or none, so requests that arrive together cannot all pass the check before any of them is counted
(R22). Routers go through ratelimit.attempt(), which takes back what succeeded. The same behaviour from the Redis
version (roadmap 0.2.4), shared by every worker and instance; when Redis cannot be reached, nothing is let through
unlimited: 503."""
import logging
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import redis
from fastapi import HTTPException

from app.core import ratelimit
from app.core.ratelimit import LimiterDown, RedisWindow, SlidingWindow

from tests.conftest import TEST_REDIS_URL, free_port, needs_redis, redis_prefix, run_py

SECRET = "test-secret-key-that-is-long-enough-32+chars"


@pytest.fixture(params=["memory", "redis"])
def any_lim(request):
    """Each version of the limiter: in this process, and in Redis (TEST_REDIS_URL)."""
    return SlidingWindow() if request.param == "memory" else request.getfixturevalue("redis_window")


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


def test_an_attempt_is_refused_at_the_limit_without_being_counted(any_lim):
    got = [any_lim.acquire({"a": 3}, 60) for _ in range(5)]
    assert [g is not None for g in got] == [True, True, True, False, False]
    assert any_lim.count("a", 60) == 3


def test_several_limits_are_all_or_nothing(any_lim):
    lim = any_lim
    lim.acquire({"a": 2}, 60), lim.acquire({"a": 2}, 60)
    assert lim.acquire({"a": 2, "b": 5}, 60) is None           # a is full ...
    assert lim.count("b", 60) == 0                             # ... so b was not counted either
    assert lim.acquire({"b": 5, "c": 5}, 60) is not None
    assert (lim.count("b", 60), lim.count("c", 60)) == (1, 1)


def test_release_takes_back_exactly_that_attempt_once(any_lim):
    lim = any_lim
    first, _ = lim.acquire({"a": 2, "b": 9}, 60), lim.acquire({"a": 2}, 60)
    assert lim.acquire({"a": 2}, 60) is None
    lim.release(first)
    assert (lim.count("a", 60), lim.count("b", 60)) == (1, 0)
    lim.release(first)                                         # again: the other attempt stays
    assert lim.count("a", 60) == 1
    assert lim.acquire({"a": 2}, 60) is not None


def test_clear_and_reset(any_lim):
    lim = any_lim
    lim.acquire({"a": 5}, 10), lim.acquire({"b": 5}, 10)
    lim.clear("a")
    assert (lim.count("a", 10), lim.count("b", 10)) == (0, 1)
    lim.reset()
    assert lim.count("b", 10) == 0


def test_a_burst_from_50_threads_gets_exactly_the_limit(any_lim):
    lim, start = any_lim, threading.Barrier(50)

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


# ---- the Redis version
def raw():
    return redis.Redis.from_url(TEST_REDIS_URL)


def names(window):
    return sorted(k.decode() for k in raw().scan_iter(match=window.prefix + "*"))


@needs_redis
def test_redis_keys_name_no_email_or_ip_and_expire_with_their_window(redis_window):
    redis_window.acquire({"login:email-ip:ann@acme.com|203.0.113.7": 5, "login:ip:203.0.113.7": 20}, 0.4)
    keys = names(redis_window)
    assert len(keys) == 2 and all(re.fullmatch(re.escape(redis_window.prefix) + r"login:[0-9a-f]{32}", k) for k in keys)
    assert not any("acme" in k or "203.0.113" in k for k in keys)            # HMACs of the names: no personal data
    assert all(0 < raw().pttl(k) <= 400 for k in keys)                        # each key lives one window at most
    time.sleep(0.6)
    assert names(redis_window) == [] and redis_window.count("login:ip:203.0.113.7", 0.4) == 0


@needs_redis
def test_a_redis_key_never_holds_more_attempts_than_its_limit(redis_window):
    for _ in range(50):
        redis_window.acquire({"k": 3}, 60)
    (key,) = names(redis_window)
    assert raw().zcard(key) == 3


@needs_redis
def test_reset_removes_only_its_own_keys(redis_window):
    other = RedisWindow(TEST_REDIS_URL, redis_prefix(), SECRET)
    try:
        redis_window.acquire({"a": 5}, 60), other.acquire({"a": 5}, 60)
        redis_window.reset()
        assert (redis_window.count("a", 60), other.count("a", 60)) == (0, 1)
    finally:
        other.reset()


@needs_redis
def test_two_instances_sharing_redis_enforce_one_combined_limit(redis_window):
    """Two app instances (or workers): their own connections, one Redis, one limit."""
    other = RedisWindow(TEST_REDIS_URL, redis_window.prefix, SECRET)
    got = [w.acquire({"login:email-ip:x": 5}, 60) for w in (redis_window, other) * 3]
    assert [g is not None for g in got] == [True] * 5 + [False]
    assert other.acquire({"login:email-ip:x": 5}, 60) is None and redis_window.count("login:email-ip:x", 60) == 5
    redis_window.reset()
    start = threading.Barrier(40)

    def one(i):
        start.wait()
        return (redis_window, other)[i % 2].acquire({"burst": 5}, 60)
    with ThreadPoolExecutor(40) as pool:
        assert sum(g is not None for g in pool.map(one, range(40))) == 5


# ---- Redis down: fail closed, quickly, without the password in the log
@pytest.fixture
def hanging_server():
    """Accepts connections and never answers: a Redis that hangs."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(50)
    yield srv.getsockname()[1]
    srv.close()


@pytest.mark.parametrize("server", ["closed port", "hanging"])
def test_an_unreachable_redis_refuses_quickly_and_is_logged_without_the_password(server, hanging_server, caplog):
    port = free_port() if server == "closed port" else hanging_server
    window = RedisWindow(f"redis://:not-the-password@127.0.0.1:{port}/0", redis_prefix(), SECRET)
    caplog.set_level(logging.WARNING, logger="erp.ratelimit")
    began = time.monotonic()
    for call in (lambda: window.acquire({"a": 5}, 60), lambda: window.count("a", 60), lambda: window.clear("a")):
        with pytest.raises(LimiterDown):
            call()
    assert time.monotonic() - began < 5                                      # 0.5 s timeouts, no retries
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1 and "Rate limiter unavailable" in warnings[0]   # once a minute, not per request
    assert "not-the-password" not in caplog.text


def test_attempt_answers_503_when_the_limiter_is_down_and_clear_does_not_fail():
    window = RedisWindow(f"redis://127.0.0.1:{free_port()}/0", redis_prefix(), SECRET)
    before = ratelimit.current()
    ratelimit.use(window)
    try:
        with pytest.raises(HTTPException) as e:
            with ratelimit.attempt({"a": 5}, 60, "Too many"):
                pytest.fail("the block must not run")
        assert (e.value.status_code, e.value.detail) == (503, "Temporarily unavailable; try again shortly")
        ratelimit.clear("a")                                                  # a success's clean-up never fails it
    finally:
        ratelimit.use(before)


# ---- a key flood shows in the log: a warning past 80% of Redis maxmemory, at most once a minute
def test_a_warning_when_redis_memory_passes_80_percent_of_maxmemory(caplog, monkeypatch):
    window = RedisWindow(f"redis://127.0.0.1:{free_port()}/0", "erp:rl:", SECRET)
    use = {"now": (85, 100)}
    monkeypatch.setattr(window, "memory_use", lambda: use["now"])
    caplog.set_level(logging.WARNING, logger="erp.ratelimit")
    window.check_memory()
    assert [r.getMessage() for r in caplog.records] == [
        "Redis memory use is 85% of maxmemory (85 of 100 bytes): a flood of rate-limit keys? At 100% Redis evicts "
        "keys or refuses writes, as its maxmemory-policy says"]
    window.check_memory()                                                     # within the minute: not again
    assert len(caplog.records) == 1
    for use["now"] in [(79, 100), (5000, 0)]:                                 # under 80%; no maxmemory set
        caplog.clear()
        window._next_memory_check = 0
        window.check_memory()
        assert caplog.records == []


def test_redis_memory_that_cannot_be_read_is_said_once_and_never_fails_a_request(caplog, monkeypatch):
    window = RedisWindow(f"redis://127.0.0.1:{free_port()}/0", "erp:rl:", SECRET)

    def forbidden():
        raise redis.ResponseError("NOPERM this user has no permissions to run the 'info' command")
    monkeypatch.setattr(window, "memory_use", forbidden)
    caplog.set_level(logging.WARNING, logger="erp.ratelimit")
    for _ in range(3):
        window._next_memory_check = 0
        window.check_memory()
    assert [r.getMessage() for r in caplog.records] == [
        "Cannot read Redis memory use (ResponseError); no warning when it fills up"]


@needs_redis
def test_redis_memory_use_is_read_from_the_server(redis_window):
    used, maximum = redis_window.memory_use()
    assert 0 < used and maximum >= 0


# ---- settings, checked when the API starts (a fresh process each): RATE_LIMIT_BACKEND, REDIS_URL
STARTUP = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
           "with TestClient(app) as c:\n"
           "    print('health', c.get('/health').status_code)\n")


def start(tmp_path, env_name="production", **env):
    return run_py(STARTUP, ENV=env_name, SECRET_KEY="s" * 40, EMAIL_BACKEND="disabled" if env_name == "production"
                  else "outbox", DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/rl.db", **env)


@pytest.mark.parametrize("env_name, env, message", [
    ("production", {}, "RATE_LIMIT_BACKEND must be set in production: redis (with REDIS_URL), or memory for a "
                       "single process"),
    ("dev", {"RATE_LIMIT_BACKEND": "valkey"}, "RATE_LIMIT_BACKEND must be memory or redis"),
    ("production", {"RATE_LIMIT_BACKEND": "redis"}, "RATE_LIMIT_BACKEND=redis needs REDIS_URL (redis:// or rediss://)"),
    ("production", {"RATE_LIMIT_BACKEND": "redis", "REDIS_URL": "http://:pw-in-url@cache:6379"},
     "REDIS_URL must start with redis:// or rediss://"),
    ("dev", {"RATE_LIMIT_BACKEND": "redis", "REDIS_URL": "redis://:pw-in-url@cache:notaport/0"},
     "REDIS_URL is not a valid redis:// URL"),
    ("dev", {"REDIS_URL": "redis://:pw-in-url@cache:6379/0"},
     "REDIS_URL is set but RATE_LIMIT_BACKEND is memory: set RATE_LIMIT_BACKEND=redis, or remove REDIS_URL"),
], ids=["production-unset", "unknown", "redis-without-url", "not-redis-url", "bad-port", "url-with-memory"])
def test_the_api_refuses_to_start_with_bad_rate_limit_settings(tmp_path, env_name, env, message):
    r = start(tmp_path, env_name, **env)
    assert r.returncode != 0 and f"Refusing to start: {message}" in r.stderr, r.stdout + r.stderr[-1500:]
    assert "pw-in-url" not in r.stderr


def test_memory_in_production_starts_and_says_it_is_for_one_process(tmp_path):
    r = start(tmp_path, RATE_LIMIT_BACKEND="memory")
    assert r.returncode == 0 and r.stdout.split() == ["health", "200"], r.stdout + r.stderr[-1500:]
    assert ("WARNING erp.ratelimit Rate limits are kept in this process (RATE_LIMIT_BACKEND=memory): run a single "
            "worker" in r.stderr)


def test_memory_is_the_default_outside_production(tmp_path):
    r = start(tmp_path, "dev")
    assert r.returncode == 0 and "Rate limits" not in r.stderr, r.stdout + r.stderr[-1500:]


@needs_redis
def test_redis_in_production_starts_and_logs_its_memory_settings_without_the_password(tmp_path):
    r = start(tmp_path, RATE_LIMIT_BACKEND="redis", REDIS_URL=TEST_REDIS_URL, RATE_LIMIT_PREFIX=redis_prefix())
    assert r.returncode == 0 and r.stdout.split() == ["health", "200"], r.stdout + r.stderr[-1500:]
    assert re.search(r"INFO erp.ratelimit Rate limits are kept in Redis \(maxmemory \d+ bytes, policy [a-z-]+\)", r.stderr)
    password = redis.connection.parse_url(TEST_REDIS_URL).get("password")
    assert not password or password not in r.stderr


def test_the_settings_never_show_the_redis_url():
    import dataclasses

    from app.core.config import Settings
    shown = repr(dataclasses.replace(Settings(), redis_url="redis://:pw-in-url@cache:6379/0"))
    assert "pw-in-url" not in shown and "redis_url" not in shown
