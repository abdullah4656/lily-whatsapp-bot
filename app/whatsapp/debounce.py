"""Per-conversation debounce (spec §6): customers often split one thought over several bubbles.

touch(key) (re)starts a quiet timer; when nobody touched the key for `delay` seconds the handler
runs once for everything received. `max_wait` caps how long a constant stream can delay an answer.
Turns of the same conversation never run in parallel; a message arriving during a turn schedules
another turn after it.

Single process only (one app instance on the VPS). Unanswered messages after a restart are picked
up by IngestService.recover().
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable

from app.logging import log


class Debouncer:
    def __init__(
        self,
        handler: Callable[[Hashable], Awaitable[None]],
        delay: float = 6.0,
        max_wait: float = 30.0,
    ) -> None:
        self.handler = handler
        self.delay = delay
        self.max_wait = max_wait
        self._timers: dict[Hashable, asyncio.Task] = {}
        self._first_touch: dict[Hashable, float] = {}
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._running: set[asyncio.Task] = set()

    def touch(self, key: Hashable) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        first = self._first_touch.setdefault(key, now)
        wait = max(0.0, min(self.delay, first + self.max_wait - now))
        old = self._timers.pop(key, None)
        if old:
            old.cancel()
        self._timers[key] = loop.create_task(self._fire_after(key, wait))

    async def _fire_after(self, key: Hashable, wait: float) -> None:
        try:
            await asyncio.sleep(wait)
        except asyncio.CancelledError:
            return
        self._timers.pop(key, None)
        self._first_touch.pop(key, None)
        task = asyncio.current_task()
        self._running.add(task)
        try:
            lock = self._locks.setdefault(key, asyncio.Lock())
            async with lock:
                await self.handler(key)
        except Exception as exc:  # noqa: BLE001 - one bad turn must not kill the loop
            log.exception("turn_failed", key=str(key), error=str(exc))
        finally:
            self._running.discard(task)

    def pending(self) -> int:
        return len(self._timers)

    async def drain(self) -> None:
        """Wait until no timer or turn is left (tests, shutdown)."""
        while self._timers or self._running:  # noqa: ASYNC110 - test/shutdown helper, short poll is fine
            await asyncio.sleep(0.01)

    async def close(self) -> None:
        for t in self._timers.values():
            t.cancel()
        self._timers.clear()
        if self._running:
            await asyncio.gather(*self._running, return_exceptions=True)
