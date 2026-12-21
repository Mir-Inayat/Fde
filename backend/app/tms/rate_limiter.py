from __future__ import annotations

import asyncio
import heapq
import time
from collections import deque
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Optional

from app.core.config import get_settings


class Priority(IntEnum):
    """Request priority lanes for the shared TMS rate limiter."""

    HIGH = 0  # Live /api/eval and chat reads/writes
    LOW = 1   # Background NDR polling


@dataclass
class _KeyState:
    timestamps: deque[float] = field(default_factory=deque)
    blocked_until: float = 0.0
    waiters: list[tuple[int, int, asyncio.Event]] = field(default_factory=list)
    seq: int = 0


class SlidingWindowRateLimiter:
    """Per-API-key sliding-window rate limiter with priority lanes.

    Keys are hashed tenant API key identifiers (`hash_api_key(api_key)`).
    Enforces at most `rpm` requests per `window_seconds` (default 60s) and
    honors server `429 Retry-After` cooldowns via `record_retry_after`.
    """

    def __init__(
        self,
        rpm: int = 27,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], asyncio.Future] = asyncio.sleep,
    ) -> None:
        if rpm <= 0:
            raise ValueError("rpm must be positive")
        self.rpm = int(rpm)
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._sleep = sleep
        self._keys: dict[str, _KeyState] = {}

    def _state(self, key_hash: str) -> _KeyState:
        state = self._keys.get(key_hash)
        if state is None:
            state = _KeyState()
            self._keys[key_hash] = state
        return state

    def _prune(self, state: _KeyState, now: float) -> None:
        cutoff = now - self.window_seconds
        while state.timestamps and state.timestamps[0] <= cutoff:
            state.timestamps.popleft()

    def _wait_seconds(self, state: _KeyState, now: float) -> float:
        self._prune(state, now)
        wait = 0.0
        if state.blocked_until > now:
            wait = max(wait, state.blocked_until - now)
        if len(state.timestamps) >= self.rpm:
            oldest = state.timestamps[0]
            wait = max(wait, (oldest + self.window_seconds) - now)
        return max(0.0, wait)

    def _wake_head(self, state: _KeyState) -> None:
        while state.waiters:
            _, _, ev = state.waiters[0]
            if not ev.is_set():
                ev.set()
                return
            heapq.heappop(state.waiters)

    def record_retry_after(self, key_hash: str, seconds: float) -> None:
        """Pause outbound requests for `key_hash` for at least `seconds`."""
        state = self._state(key_hash)
        delay = max(0.0, float(seconds))
        target = self._clock() + delay
        if target > state.blocked_until:
            state.blocked_until = target

    async def acquire(
        self,
        key_hash: str,
        priority: Priority = Priority.HIGH,
    ) -> None:
        """Wait until a rate-limit slot is available for `key_hash`."""
        state = self._state(key_hash)
        now = self._clock()

        if not state.waiters and self._wait_seconds(state, now) == 0.0:
            state.timestamps.append(now)
            return

        state.seq += 1
        entry_prio = int(priority)
        entry_seq = state.seq
        event = asyncio.Event()
        entry = (entry_prio, entry_seq, event)
        heapq.heappush(state.waiters, entry)

        try:
            while True:
                # Yield until we are at the head of the priority heap.
                while state.waiters and state.waiters[0] is not entry:
                    event.clear()
                    # If the current head is lower priority than us (shouldn't
                    # happen with a min-heap) or already gone, break and recheck.
                    if state.waiters[0][0] > entry_prio:
                        break
                    try:
                        await asyncio.wait_for(event.wait(), timeout=0.05)
                    except asyncio.TimeoutError:
                        pass

                now = self._clock()
                wait = self._wait_seconds(state, now)
                if wait <= 0.0 and state.waiters and state.waiters[0] is entry:
                    heapq.heappop(state.waiters)
                    state.timestamps.append(now)
                    self._wake_head(state)
                    return

                # Sleep only as long as needed, capped so newly arriving
                # HIGH-priority callers can preempt smoothly.
                sleep_for = min(wait, 0.25) if wait > 0.0 else 0.01
                await self._sleep(sleep_for)
        except BaseException:
            # Remove cancelled waiter so it doesn't stall the queue.
            try:
                state.waiters.remove(entry)
                heapq.heapify(state.waiters)
            except ValueError:
                pass
            self._wake_head(state)
            raise

    def reset(self) -> None:
        """Clear all tracked windows (primarily for tests)."""
        self._keys.clear()


_rate_limiter: Optional[SlidingWindowRateLimiter] = None


def get_rate_limiter(rpm: Optional[int] = None) -> SlidingWindowRateLimiter:
    """Return the process-wide shared `SlidingWindowRateLimiter` singleton."""
    global _rate_limiter
    if _rate_limiter is None:
        effective_rpm = rpm if rpm is not None else get_settings().TMS_RATE_LIMIT_RPM
        _rate_limiter = SlidingWindowRateLimiter(rpm=effective_rpm)
    return _rate_limiter


def reset_rate_limiter() -> None:
    """Reset the singleton limiter (for test isolation)."""
    global _rate_limiter
    _rate_limiter = None
