"""Local record of the holds the bot created (schema bot.bot_holds, spec §14.4)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import HoldStatus, HoldType, Slot


@dataclass(frozen=True)
class BotHold:
    hold_id: UUID
    conversation_id: UUID
    product_id: str
    booking_date: date
    slot: Slot
    hold_type: HoldType
    status: HoldStatus
    expires_at: datetime
    idempotency_key: str | None = None
    reminder_sent_at: datetime | None = None
    nudge_sent_at: datetime | None = None


class BotHoldStore(ABC):
    @abstractmethod
    async def add(self, hold: BotHold) -> None: ...

    @abstractmethod
    async def get(self, hold_id: UUID) -> BotHold | None: ...

    @abstractmethod
    async def active_for_conversation(self, conversation_id: UUID) -> list[BotHold]: ...

    @abstractmethod
    async def set_status(self, hold_id: UUID, status: HoldStatus) -> None: ...

    @abstractmethod
    async def set_type_and_expiry(
        self, hold_id: UUID, hold_type: HoldType, expires_at: datetime
    ) -> None: ...

    @abstractmethod
    async def list_active(self) -> list[BotHold]:
        """Every active hold of every conversation (jobs, backup poll)."""

    @abstractmethod
    async def status_counts(self, since: datetime) -> dict[str, int]:
        """How many holds made since `since` are active / converted (paid) / expired / released."""

    @abstractmethod
    async def mark(
        self,
        hold_id: UUID,
        reminder_sent_at: datetime | None = None,
        nudge_sent_at: datetime | None = None,
    ) -> None: ...


class InMemoryBotHoldStore(BotHoldStore):
    def __init__(self) -> None:
        self.rows: dict[UUID, BotHold] = {}

    async def add(self, hold: BotHold) -> None:
        self.rows[hold.hold_id] = hold

    async def get(self, hold_id: UUID) -> BotHold | None:
        return self.rows.get(hold_id)

    async def active_for_conversation(self, conversation_id: UUID) -> list[BotHold]:
        return [
            h
            for h in self.rows.values()
            if h.conversation_id == conversation_id and h.status is HoldStatus.ACTIVE
        ]

    async def set_status(self, hold_id: UUID, status: HoldStatus) -> None:
        self.rows[hold_id] = replace(self.rows[hold_id], status=status)

    async def set_type_and_expiry(
        self, hold_id: UUID, hold_type: HoldType, expires_at: datetime
    ) -> None:
        self.rows[hold_id] = replace(self.rows[hold_id], hold_type=hold_type, expires_at=expires_at)

    async def list_active(self) -> list[BotHold]:
        return [h for h in self.rows.values() if h.status is HoldStatus.ACTIVE]

    async def status_counts(self, since: datetime) -> dict[str, int]:
        counts: dict[str, int] = {}
        for h in self.rows.values():  # in-memory holds keep no creation time: all of them
            counts[h.status.value] = counts.get(h.status.value, 0) + 1
        return counts

    async def mark(self, hold_id, reminder_sent_at=None, nudge_sent_at=None) -> None:
        h = self.rows[hold_id]
        self.rows[hold_id] = replace(
            h,
            reminder_sent_at=reminder_sent_at or h.reminder_sent_at,
            nudge_sent_at=nudge_sent_at or h.nudge_sent_at,
        )


class PostgresBotHoldStore(BotHoldStore):
    _COLS = (
        "hold_id, conversation_id, product_id, booking_date, slot, hold_type, status, expires_at, "
        "idempotency_key, reminder_sent_at, nudge_sent_at"
    )
    _INSERT_COLS = "hold_id, conversation_id, product_id, booking_date, slot, hold_type, status, expires_at, idempotency_key"

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    @staticmethod
    def _row(r) -> BotHold:
        return BotHold(
            hold_id=r.hold_id,
            conversation_id=r.conversation_id,
            product_id=r.product_id,
            booking_date=r.booking_date,
            slot=Slot(r.slot),
            hold_type=HoldType(r.hold_type),
            status=HoldStatus(r.status),
            expires_at=r.expires_at,
            idempotency_key=r.idempotency_key,
            reminder_sent_at=r.reminder_sent_at,
            nudge_sent_at=r.nudge_sent_at,
        )

    async def add(self, hold: BotHold) -> None:
        async with self._sessions() as s, s.begin():
            await s.execute(
                text(
                    f"insert into bot.bot_holds ({self._INSERT_COLS}) values (:hold_id, :conversation_id, "
                    ":product_id, :booking_date, :slot, :hold_type, :status, :expires_at, :idempotency_key) "
                    "on conflict (hold_id) do update set status = excluded.status, "
                    "hold_type = excluded.hold_type, expires_at = excluded.expires_at, updated_at = now()"
                ),
                {
                    "hold_id": hold.hold_id,
                    "conversation_id": hold.conversation_id,
                    "product_id": hold.product_id,
                    "booking_date": hold.booking_date,
                    "slot": hold.slot.value,
                    "hold_type": hold.hold_type.value,
                    "status": hold.status.value,
                    "expires_at": hold.expires_at,
                    "idempotency_key": hold.idempotency_key,
                },
            )

    async def get(self, hold_id: UUID) -> BotHold | None:
        async with self._sessions() as s:
            r = (
                await s.execute(
                    text(f"select {self._COLS} from bot.bot_holds where hold_id = :h"),
                    {"h": hold_id},
                )
            ).first()
        return self._row(r) if r else None

    async def active_for_conversation(self, conversation_id: UUID) -> list[BotHold]:
        async with self._sessions() as s:
            rows = (
                await s.execute(
                    text(
                        f"select {self._COLS} from bot.bot_holds where conversation_id = :c and status = 'active'"
                    ),
                    {"c": conversation_id},
                )
            ).all()
        return [self._row(r) for r in rows]

    async def set_status(self, hold_id: UUID, status: HoldStatus) -> None:
        async with self._sessions() as s, s.begin():
            await s.execute(
                text("update bot.bot_holds set status = :s, updated_at = now() where hold_id = :h"),
                {"s": status.value, "h": hold_id},
            )

    async def set_type_and_expiry(
        self, hold_id: UUID, hold_type: HoldType, expires_at: datetime
    ) -> None:
        async with self._sessions() as s, s.begin():
            await s.execute(
                text(
                    "update bot.bot_holds set hold_type = :t, expires_at = :e, updated_at = now() where hold_id = :h"
                ),
                {"t": hold_type.value, "e": expires_at, "h": hold_id},
            )

    async def list_active(self) -> list[BotHold]:
        async with self._sessions() as s:
            rows = (
                await s.execute(
                    text(f"select {self._COLS} from bot.bot_holds where status = 'active'")
                )
            ).all()
        return [self._row(r) for r in rows]

    async def mark(self, hold_id, reminder_sent_at=None, nudge_sent_at=None) -> None:
        async with self._sessions() as s, s.begin():
            await s.execute(
                text(
                    "update bot.bot_holds set reminder_sent_at = coalesce(:r, reminder_sent_at), "
                    "nudge_sent_at = coalesce(:n, nudge_sent_at), updated_at = now() where hold_id = :h"
                ),
                {"r": reminder_sent_at, "n": nudge_sent_at, "h": hold_id},
            )

    async def status_counts(self, since: datetime) -> dict[str, int]:
        sql = text(
            "select status, count(*) from bot.bot_holds where created_at >= :since group by status"
        )
        async with self._sessions() as s:
            return {r[0]: int(r[1]) for r in (await s.execute(sql, {"since": since})).all()}
