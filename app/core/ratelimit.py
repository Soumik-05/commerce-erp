"""In-process sliding-window limiter. Fine for one worker; use Redis when running several."""
import threading
import time
from collections import defaultdict, deque


class SlidingWindow:
    def __init__(self):
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key, window, now):
        q = self._events[key]
        while q and q[0] <= now - window:
            q.popleft()
        return q

    def count(self, key, window):
        with self._lock:
            return len(self._prune(key, window, time.monotonic()))

    def record(self, key, window):
        with self._lock:
            now = time.monotonic()
            self._prune(key, window, now).append(now)

    def clear(self, key):
        with self._lock:
            self._events.pop(key, None)

    def reset(self):
        with self._lock:
            self._events.clear()


limiter = SlidingWindow()
