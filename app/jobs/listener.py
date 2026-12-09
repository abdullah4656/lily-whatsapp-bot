"""LISTEN hold_converted (spec §14.4): a dedicated asyncpg connection (session-mode pooler or
direct connection; the transaction pooler cannot LISTEN). Reconnects with backoff. The 2-minute
backup poll (HoldJobs.backup_poll) covers anything missed while disconnected."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.logging import log

CHANNEL = "hold_converted"


def asyncpg_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)


class HoldConversionListener:
    def __init__(
        self,
        dsn: str,
        handler: Callable[[UUID, Any], Awaitable[Any]],
        max_backoff: float = 60.0,
    ) -> None:
        self.dsn = asyncpg_dsn(dsn)
        self.handler = handler
        self.max_backoff = max_backoff
        self.connected = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._pending: set[asyncio.Task] = set()

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    def _on_notify(self, conn, pid, channel, payload) -> None:
        try:
            data = json.loads(payload)
            hold_id = UUID(data["hold_id"])
        except (ValueError, KeyError, TypeError):
            log.warning("bad_hold_converted_payload", payload=payload)
            return
        task = asyncio.get_running_loop().create_task(self._handle(hold_id, data.get("booking_id")))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _handle(self, hold_id: UUID, booking_id: Any) -> None:
        try:
            await self.handler(hold_id, booking_id)
        except Exception as exc:  # noqa: BLE001 - the backup poll retries
            log.exception("hold_converted_handler_failed", hold_id=str(hold_id), error=str(exc))

    async def _run(self) -> None:
        import asyncpg

        backoff = 1.0
        while True:
            conn = None
            try:
                conn = await asyncpg.connect(self.dsn, statement_cache_size=0)
                await conn.add_listener(CHANNEL, self._on_notify)
                log.info("listening", channel=CHANNEL)
                self.connected.set()
                backoff = 1.0
                while not conn.is_closed():
                    await asyncio.sleep(5)
                    await conn.execute("select 1")  # notice a dropped connection
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("listen_failed", error=str(exc), retry_in=backoff)
            finally:
                self.connected.clear()
                if conn is not None and not conn.is_closed():
                    await conn.close()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.max_backoff)
