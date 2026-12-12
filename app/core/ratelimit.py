"""Rate limiting. Routers use the Limiter interface; SlidingWindow keeps the events in this process, which is right
for one worker only: N workers allow N times the attempts and a restart forgets them (a shared Redis version is
roadmap 0.2). Its memory is bounded: a key goes as soon as its events expire (when read, and in a sweep at most
every sweep_every seconds), and past max_keys the least recently recorded keys are dropped."""
import threading
import time
from collections import OrderedDict
from typing import Callable, Protocol


class Limiter(Protocol):
    def count(self, key: str, window: float) -> int: ...
    def record(self, key: str, window: float) -> None: ...
    def clear(self, key: str) -> None: ...
    def reset(self) -> None: ...


class SlidingWindow:
    def __init__(self, max_keys: int = 50_000, sweep_every: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        # key -> (window, event times); least recently recorded first
        self._keys: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()
        self._lock = threading.Lock()
        self._max_keys, self._sweep_every, self._clock = max_keys, sweep_every, clock
        self._next_sweep = clock() + sweep_every

    def _live(self, key: str, now: float, window: float | None = None) -> list[float]:
        """The key's events inside the window (default: the one it was recorded with); drops the key if none."""
        entry = self._keys.get(key)
        if entry is None:
            return []
        stored, times = entry
        live = [t for t in times if t > now - (window or stored)]
        if live:
            self._keys[key] = (stored, live)  # keeps its place in the order
        else:
            del self._keys[key]
        return live

    def count(self, key: str, window: float) -> int:
        with self._lock:
            return len(self._live(key, self._clock(), window))

    def record(self, key: str, window: float) -> None:
        with self._lock:
            now = self._clock()
            if now >= self._next_sweep:
                for k in list(self._keys):
                    self._live(k, now)
                self._next_sweep = now + self._sweep_every
            live = self._live(key, now, window)
            live.append(now)
            self._keys[key] = (window, live)
            self._keys.move_to_end(key)
            while len(self._keys) > self._max_keys:
                self._keys.popitem(last=False)

    def clear(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._keys.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._keys)


limiter: Limiter = SlidingWindow()
