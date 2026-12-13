"""Rate limiting. Routers use attempt() and clear(); the limiter behind them is current(), chosen by
RATE_LIMIT_BACKEND and checked when the API starts (check_at_startup).

An attempt is checked and counted in one atomic step (acquire): every limit under its count and then all of them
counted, or none (R22). Before, routers counted first and recorded failures after the password check, so requests
arriving together all passed the check before any was counted. A successful attempt is taken back (release), so only
failures count, unless every attempt counts (signup, reset requests).

SlidingWindow (memory) keeps the attempts in this process, which is right for one worker only: N workers allow N
times the attempts and a restart forgets them. Its memory is bounded: a key goes as soon as its attempts expire
(when read, and in a sweep at most every sweep_every seconds), a key never holds more attempts than its limit, and
past max_keys the least recently counted keys are dropped (R5).

RedisWindow (redis, roadmap 0.2.4) keeps them in Redis, shared by every worker and instance. When Redis cannot be
reached the limited endpoints answer 503: nothing is let through unlimited."""
import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Protocol

import redis
from fastapi import HTTPException
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.core.config import settings

log = logging.getLogger("erp.ratelimit")
UNAVAILABLE = "Temporarily unavailable; try again shortly"


class LimiterDown(Exception):
    """The limiter cannot be reached: the request is refused (503), never let through unlimited."""


@dataclass
class Attempt:
    """One attempt counted against some keys; token tells it apart from the others, so it can be taken back."""
    keys: tuple[str, ...]
    token: str
    failed: bool = False

    def fail(self) -> None:
        """A wrong guess (password, code, reset link): it stays counted."""
        self.failed = True


class Limiter(Protocol):
    def acquire(self, limits: dict[str, int], window: float) -> Attempt | None:
        """Counts one attempt against every key (key -> attempts allowed per window) if all are under their limit;
        None, and nothing counted, if any is not."""
    def release(self, attempt: Attempt) -> None:
        """Takes the attempt back from its keys (again: nothing more goes)."""
    def clear(self, key: str) -> None: ...
    def count(self, key: str, window: float) -> int: ...
    def reset(self) -> None: ...


class SlidingWindow:
    def __init__(self, max_keys: int = 50_000, sweep_every: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        # key -> (window, [(time, token)]); least recently counted first
        self._keys: OrderedDict[str, tuple[float, list[tuple[float, str]]]] = OrderedDict()
        self._lock = threading.Lock()
        self._max_keys, self._sweep_every, self._clock = max_keys, sweep_every, clock
        self._next_sweep = clock() + sweep_every

    def _live(self, key: str, now: float, window: float | None = None) -> list[tuple[float, str]]:
        """The key's attempts inside the window (default: the one it was counted with); drops the key if none."""
        entry = self._keys.get(key)
        if entry is None:
            return []
        stored, attempts = entry
        live = [a for a in attempts if a[0] > now - (window or stored)]
        if live:
            self._keys[key] = (stored, live)  # keeps its place in the order
        else:
            del self._keys[key]
        return live

    def acquire(self, limits: dict[str, int], window: float) -> Attempt | None:
        with self._lock:
            now = self._clock()
            if now >= self._next_sweep:
                for k in list(self._keys):
                    self._live(k, now)
                self._next_sweep = now + self._sweep_every
            live = {key: self._live(key, now, window) for key in limits}
            if any(len(live[key]) >= n for key, n in limits.items()):
                return None
            token = secrets.token_hex(8)
            for key in limits:
                self._keys[key] = (window, [*live[key], (now, token)])
                self._keys.move_to_end(key)
            while len(self._keys) > self._max_keys:
                self._keys.popitem(last=False)
            return Attempt(tuple(limits), token)

    def release(self, attempt: Attempt) -> None:
        with self._lock:
            for key in attempt.keys:
                entry = self._keys.get(key)
                if entry is None:
                    continue
                rest = [a for a in entry[1] if a[1] != attempt.token]
                if rest:
                    self._keys[key] = (entry[0], rest)
                else:
                    del self._keys[key]

    def count(self, key: str, window: float) -> int:
        with self._lock:
            return len(self._live(key, self._clock(), window))

    def clear(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._keys.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._keys)


# Counts one attempt against every key, or against none: all of it runs in Redis at once, so two instances cannot
# both pass the check. KEYS: the counters (sorted sets of attempt tokens scored by time). ARGV: the window in ms, the
# attempt's token, then each key's limit. Redis's own clock, so instances with different clocks agree.
_ACQUIRE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local window = tonumber(ARGV[1])
for i, key in ipairs(KEYS) do
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
  if redis.call('ZCARD', key) >= tonumber(ARGV[i + 2]) then return 0 end
end
for i, key in ipairs(KEYS) do
  redis.call('ZADD', key, now, ARGV[2])
  redis.call('PEXPIRE', key, window)
end
return 1
"""
_COUNT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
return redis.call('ZCOUNT', KEYS[1], '(' .. (now - tonumber(ARGV[1])), '+inf')
"""
MEMORY_WARNING = 0.8   # of maxmemory: a flood of keys shows in the log before Redis has to evict or refuse


class RedisWindow:
    """The limits in Redis (or Valkey), shared by every worker and instance. A key holds at most its limit of attempt
    tokens and expires one window after its last attempt, so memory is bounded by the number of live keys; Redis's
    maxmemory caps that. Key names are HMACs of the counter names under a key derived from SECRET_KEY: no email or
    IP address is stored in Redis. Every call has 0.5 s to answer and is not retried; a failure is LimiterDown."""

    def __init__(self, url: str, prefix: str, secret: str, *, timeout: float = 0.5, memory_check_every: float = 60.0):
        try:
            self._redis = redis.Redis.from_url(url, socket_timeout=timeout, socket_connect_timeout=timeout,
                                               retry=Retry(NoBackoff(), 0))
        except ValueError:   # its message may quote the URL, password included
            raise ValueError("REDIS_URL is not a valid redis:// URL") from None
        self.prefix = prefix
        self._acquire, self._count = self._redis.register_script(_ACQUIRE), self._redis.register_script(_COUNT)
        self._names_key = hmac.new(secret.encode(), b"erp rate limit keys", hashlib.sha256).digest()
        self._memory_check_every, self._next_memory_check, self._memory_unreadable = memory_check_every, 0.0, False
        self._next_down_log = 0.0

    def _name(self, key: str) -> str:
        """login:email-ip:ann@acme.com|203.0.113.7 -> <prefix>login:<32 hex>"""
        digest = hmac.new(self._names_key, key.encode(), hashlib.sha256).hexdigest()[:32]
        return f"{self.prefix}{key.split(':', 1)[0]}:{digest}"

    def _down(self, e: redis.RedisError) -> LimiterDown:
        now = time.monotonic()
        if now >= self._next_down_log:   # once a minute, not once per refused request
            self._next_down_log = now + 60
            log.warning("Rate limiter unavailable (Redis: %s: %s): sign-in, signup and password reset answer 503",
                        type(e).__name__, e)
        return LimiterDown()

    def acquire(self, limits: dict[str, int], window: float) -> Attempt | None:
        token, ms = secrets.token_hex(8), max(1, int(window * 1000))
        try:
            ok = self._acquire(keys=[self._name(k) for k in limits], args=[ms, token, *limits.values()])
        except redis.RedisError as e:
            raise self._down(e) from None
        self.check_memory()
        return Attempt(tuple(limits), token) if ok else None

    def release(self, attempt: Attempt) -> None:
        try:
            with self._redis.pipeline(transaction=False) as p:
                for key in attempt.keys:
                    p.zrem(self._name(key), attempt.token)
                p.execute()
        except redis.RedisError as e:
            raise self._down(e) from None

    def count(self, key: str, window: float) -> int:
        try:
            return int(self._count(keys=[self._name(key)], args=[max(1, int(window * 1000))]))
        except redis.RedisError as e:
            raise self._down(e) from None

    def clear(self, key: str) -> None:
        try:
            self._redis.delete(self._name(key))
        except redis.RedisError as e:
            raise self._down(e) from None

    def reset(self) -> None:
        """Deletes this limiter's keys (its prefix) and no others."""
        pattern = "".join("\\" + c if c in "*?[]\\" else c for c in self.prefix) + "*"
        try:
            batch = []
            for key in self._redis.scan_iter(match=pattern, count=1000):
                batch.append(key)
                if len(batch) == 1000:
                    self._redis.unlink(*batch)
                    batch = []
            if batch:
                self._redis.unlink(*batch)
        except redis.RedisError as e:
            raise self._down(e) from None

    def memory_use(self) -> tuple[int, int]:
        """(used_memory, maxmemory) in bytes, from INFO memory; maxmemory 0 means no limit."""
        info = self._redis.info("memory")
        return int(info["used_memory"]), int(info.get("maxmemory") or 0)

    def check_memory(self) -> None:
        """A warning, without any key, when Redis memory use passes 80% of maxmemory: a flood of keys shows before
        Redis has to evict counters or refuse writes. At most once per memory_check_every seconds; never fails a
        request."""
        now = time.monotonic()
        if self._memory_unreadable or now < self._next_memory_check:
            return
        self._next_memory_check = now + self._memory_check_every
        try:
            used, maximum = self.memory_use()
        except redis.ResponseError as e:   # INFO not allowed: a managed Redis may forbid it
            self._memory_unreadable = True
            log.warning("Cannot read Redis memory use (%s); no warning when it fills up", type(e).__name__)
            return
        except redis.RedisError:           # unreachable: the next request will say so
            return
        if maximum and used >= MEMORY_WARNING * maximum:
            log.warning("Redis memory use is %d%% of maxmemory (%d of %d bytes): a flood of rate-limit keys? At 100%% "
                        "Redis evicts keys or refuses writes, as its maxmemory-policy says", used * 100 // maximum,
                        used, maximum)

    def describe(self) -> None:
        """At startup: Redis's memory settings, or that it cannot be reached (the API starts anyway and answers 503
        on the limited endpoints until it can)."""
        try:
            used, maximum = self.memory_use()
            policy = self._redis.config_get("maxmemory-policy").get("maxmemory-policy", "unknown")
        except redis.ResponseError:
            log.info("Rate limits are kept in Redis (its memory settings cannot be read)")
            return
        except redis.RedisError as e:
            log.warning("Redis is not reachable (%s: %s): sign-in, signup and password reset answer 503 until it is",
                        type(e).__name__, e)
            return
        log.info("Rate limits are kept in Redis (maxmemory %d bytes, policy %s)", maximum, policy)
        if not maximum:
            log.warning("Redis has no maxmemory: a flood of rate-limit keys can use all of the host's memory")


def build() -> Limiter:
    """The limiter RATE_LIMIT_BACKEND names. ValueError if the settings do not add up, never quoting REDIS_URL."""
    backend, url = settings.rate_limit_backend, settings.redis_url
    if not backend:
        if settings.is_production:
            raise ValueError("RATE_LIMIT_BACKEND must be set in production: redis (with REDIS_URL), or memory for a "
                             "single process")
        backend = "memory"
    if backend not in ("memory", "redis"):
        raise ValueError("RATE_LIMIT_BACKEND must be memory or redis")
    if backend == "memory":
        if url:
            raise ValueError("REDIS_URL is set but RATE_LIMIT_BACKEND is memory: set RATE_LIMIT_BACKEND=redis, or "
                             "remove REDIS_URL")
        return SlidingWindow()
    if not url:
        raise ValueError("RATE_LIMIT_BACKEND=redis needs REDIS_URL (redis:// or rediss://)")
    if not url.startswith(("redis://", "rediss://")):
        raise ValueError("REDIS_URL must start with redis:// or rediss://")
    return RedisWindow(url, settings.rate_limit_prefix, settings.secret_key)


_current: Limiter | None = None


def current() -> Limiter:
    global _current
    if _current is None:
        _current = build()
    return _current


def check_at_startup() -> None:
    """Builds the limiter now rather than at the first sign-in (ValueError: the API must not start), and says where
    the counts are kept."""
    limiter = current()
    if isinstance(limiter, RedisWindow):
        limiter.describe()
    elif settings.is_production:
        log.warning("Rate limits are kept in this process (RATE_LIMIT_BACKEND=memory): run a single worker")


def use(limiter: Limiter) -> None:
    """Tests: the limiter for what follows."""
    global _current
    _current = limiter


@contextmanager
def attempt(limits: dict[str, int], window: float, refused: str, *, every: bool = False) -> Iterator[Attempt]:
    """One attempt at something guessable, counted against every limit at once (key -> attempts per window `window`
    seconds): 429 `refused` if any limit is reached, and then nothing is counted; 503 if the limiter cannot be
    reached. The attempt stays counted if the block calls fail() (a wrong guess), or always with every=True;
    otherwise it is taken back when the block ends, whether it succeeded or failed for another reason."""
    limiter = current()
    try:
        got = limiter.acquire(limits, window)
    except LimiterDown:
        raise HTTPException(503, UNAVAILABLE) from None
    if got is None:
        raise HTTPException(429, refused)
    try:
        yield got
    finally:
        if not (every or got.failed):
            try:
                limiter.release(got)
            except LimiterDown:   # it stays counted until its window ends: never fewer limits than intended
                pass


def clear(key: str) -> None:
    """Forgets a key's attempts (a login that succeeded ends its email-and-IP lockout); if the limiter is down they
    expire with their window instead."""
    try:
        current().clear(key)
    except LimiterDown:
        pass
