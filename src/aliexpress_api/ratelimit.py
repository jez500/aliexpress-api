"""Spacing between calls, and a pause after AliExpress blocks a backend."""

from __future__ import annotations

import asyncio
import random
import time


class Pacer:
    """Lets one call through at a time, at least `min_interval` seconds apart.

    `jitter` adds a random extra wait (0..jitter seconds). Evenly timed bursts from
    one IP are what the AliExpress anti-bot system looks for.
    """

    def __init__(self, min_interval: float, jitter: float = 0.0):
        self.min_interval = min_interval
        self.jitter = jitter
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def __aenter__(self) -> Pacer:
        await self._lock.acquire()
        wait = self.min_interval + random.uniform(0, self.jitter) - (time.monotonic() - self._last)
        if wait > 0:
            await asyncio.sleep(wait)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._last = time.monotonic()
        self._lock.release()


class Cooldown:
    """Remembers that a backend was blocked, so the service stops calling it for a while."""

    def __init__(self, seconds: int):
        self.seconds = seconds
        self._until = 0.0
        self.reason = ""

    def trip(self, reason: str) -> None:
        self._until = time.monotonic() + self.seconds
        self.reason = reason

    @property
    def active(self) -> bool:
        return time.monotonic() < self._until

    @property
    def remaining(self) -> int:
        return max(0, int(self._until - time.monotonic()))
