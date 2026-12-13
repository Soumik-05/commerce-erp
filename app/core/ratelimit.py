"""Rate limiting. Routers use attempt() and clear(); the limiter behind them is current().

An attempt is checked and counted in one atomic step (acquire): every limit under its count and then all of them
counted, or none (R22). Before, routers counted first and recorded failures after the password check, so requests
arriving together all passed the check before any was counted. A successful attempt is taken back (release), so only
failures count, unless every attempt counts (signup, reset requests).

SlidingWindow keeps the attempts in this process, which is right for one worker only: N workers allow N times the
attempts and a restart forgets them. Its memory is bounded: a key goes as soon as its attempts expire (when read,
and in a sweep at most every sweep_every seconds), a key never holds more attempts than its limit, and past max_keys
the least recently counted keys are dropped (R5)."""
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Protocol

from fastapi import HTTPException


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


_current: Limiter | None = None


def current() -> Limiter:
    global _current
    if _current is None:
        _current = SlidingWindow()
    return _current


def use(limiter: Limiter) -> None:
    """Tests: the limiter for what follows."""
    global _current
    _current = limiter


@contextmanager
def attempt(limits: dict[str, int], window: float, refused: str, *, every: bool = False) -> Iterator[Attempt]:
    """One attempt at something guessable, counted against every limit at once (key -> attempts per window `window`
    seconds): 429 `refused` if any limit is reached, and then nothing is counted. The attempt stays counted if the
    block calls fail() (a wrong guess), or always with every=True; otherwise it is taken back when the block ends,
    whether it succeeded or failed for another reason."""
    limiter = current()
    got = limiter.acquire(limits, window)
    if got is None:
        raise HTTPException(429, refused)
    try:
        yield got
    finally:
        if not (every or got.failed):
            limiter.release(got)


def clear(key: str) -> None:
    """Forgets a key's attempts (a login that succeeded ends its email-and-IP lockout)."""
    current().clear(key)
