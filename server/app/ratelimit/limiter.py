from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
import math
import threading
import time
from typing import Protocol


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, window_s: int) -> Decision: ...
    def peek(self, key: str, limit: int, window_s: int) -> Decision: ...
    def add(self, key: str, window_s: int) -> None: ...
    def reset(self) -> None: ...


class InMemorySlidingWindow:
    """Thread-safe sliding-window rate limiter with bounded LRU key storage."""

    def __init__(
        self,
        max_keys: int = 100_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_keys = max(1, max_keys)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune(self, key: str, now: float, window_s: int) -> deque[float] | None:
        dq = self._entries.get(key)
        if dq is None:
            return None
        cutoff = now - window_s
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return dq

    def _ensure_deque(self, key: str) -> deque[float]:
        dq = self._entries.get(key)
        if dq is not None:
            self._entries.move_to_end(key)
            return dq
        while len(self._entries) >= self._max_keys:
            self._entries.popitem(last=False)
        dq = deque()
        self._entries[key] = dq
        return dq

    def _evaluate(self, dq: deque[float] | None, limit: int, now: float, window_s: int) -> Decision:
        if dq is None or len(dq) < limit:
            return Decision(allowed=True, retry_after=0)
        oldest = dq[0]
        retry_after = max(1, math.ceil(oldest + window_s - now))
        return Decision(allowed=False, retry_after=retry_after)

    def hit(self, key: str, limit: int, window_s: int) -> Decision:
        with self._lock:
            now = self._clock()
            dq = self._prune(key, now, window_s)
            dec = self._evaluate(dq, limit, now, window_s)
            if dec.allowed:
                target = dq if dq is not None else self._ensure_deque(key)
                target.append(now)
            return dec

    def peek(self, key: str, limit: int, window_s: int) -> Decision:
        with self._lock:
            now = self._clock()
            dq = self._prune(key, now, window_s)
            return self._evaluate(dq, limit, now, window_s)

    def add(self, key: str, window_s: int) -> None:
        with self._lock:
            now = self._clock()
            dq = self._prune(key, now, window_s)
            target = dq if dq is not None else self._ensure_deque(key)
            target.append(now)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()
