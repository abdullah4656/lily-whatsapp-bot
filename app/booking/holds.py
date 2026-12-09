"""Holds (spec §4.2): soft (customer thinking) and payment (bill accepted).

A hold blocks the slot on WhatsApp AND on the website. The database decides (create/upgrade
functions); this service keeps the bot's local record in step and one active hold per conversation.
Reminder / expiry / nudge jobs come in Phase 5.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from app.catalog import Catalog
from app.domain.enums import HoldStatus, HoldType, Slot
from app.domain.time import now_kuwait, slot_start
from app.repositories.booking import BookingRepository, HoldRequest
from app.repositories.bot_holds import BotHold, BotHoldStore


@dataclass(frozen=True)
class HoldOutcome:
    status: str  # held | <availability status> | idempotency_key_used
    hold_id: UUID | None = None
    expires_at: datetime | None = None
    hold_type: HoldType | None = None

    @property
    def held(self) -> bool:
        return self.status == "held"

    def to_tool_output(self) -> dict:
        if self.held:
            return {
                "status": "held",
                "hold_id": str(self.hold_id),
                "expires_at": self.expires_at.isoformat(),
            }
        return {
            "status": "slot_taken" if self.status in _TAKEN else self.status,
            "reason": self.status,
        }


_TAKEN = {"package_booked", "linked_booked", "period_full", "blocked"}


class HoldService:
    def __init__(
        self,
        repo: BookingRepository,
        store: BotHoldStore,
        catalog: Catalog,
        clock: Callable[[], datetime] = now_kuwait,
    ) -> None:
        self.repo = repo
        self.store = store
        self.catalog = catalog
        self.clock = clock

    def _minutes(self, hold_type: HoldType) -> int:
        key = "soft_hold_minutes" if hold_type is HoldType.SOFT else "payment_hold_minutes"
        return int(self.catalog.setting(key))

    def _payment_would_miss_24h(self, day: date, slot: Slot) -> bool:
        latest_payment = self.clock() + timedelta(minutes=self._minutes(HoldType.PAYMENT))
        return slot_start(day, slot) < latest_payment + timedelta(hours=24)

    async def active_hold(self, conversation_id: UUID) -> BotHold | None:
        holds = await self.store.active_for_conversation(conversation_id)
        return max(holds, key=lambda h: h.expires_at) if holds else None

    async def hold(
        self,
        conversation_id: UUID,
        phone: str,
        package_key: str,
        day: date,
        slot: Slot,
        hold_type: HoldType,
        capacity_override: bool = False,
        idempotency_key: str | None = None,
    ) -> HoldOutcome:
        """Hold (or keep holding) this slot for the conversation.

        Same product/date/slot already held → upgraded/extended in one DB transaction.
        A different slot held before → released once the new hold succeeds.
        """
        package = self.catalog.package(package_key)
        minutes = self._minutes(hold_type)
        if hold_type is HoldType.PAYMENT and self._payment_would_miss_24h(day, slot):
            # Spec §14.12 open item 2, option (a): a payment that lands after the 24h cut-off
            # would be rejected by the trigger and refunded. Escalate under_24h instead.
            return HoldOutcome("under_24h")
        existing = await self.store.active_for_conversation(conversation_id)
        same = [
            h
            for h in existing
            if (h.product_id, h.booking_date, h.slot) == (package.product_id, day, slot)
        ]

        if same:
            current = same[0]
            # Never shorten a payment hold back to a soft one.
            new_type = (
                HoldType.PAYMENT
                if HoldType.PAYMENT in (hold_type, current.hold_type)
                else hold_type
            )
            up = await self.repo.upgrade_hold(current.hold_id, new_type, self._minutes(new_type))
            if up.held:
                await self.store.set_type_and_expiry(current.hold_id, new_type, up.expires_at)
                return HoldOutcome("held", current.hold_id, up.expires_at, new_type)
            await self.store.set_status(current.hold_id, HoldStatus.EXPIRED)  # gone in the DB
            existing = [h for h in existing if h.hold_id != current.hold_id]

        result = await self.repo.create_hold(
            HoldRequest(
                product_id=package.product_id,
                booking_date=day,
                slot=slot,
                hold_type=hold_type,
                minutes=minutes,
                conversation_id=conversation_id,
                phone=phone,
                capacity_override=capacity_override,
                idempotency_key=idempotency_key,
            )
        )
        if not result.held:
            return HoldOutcome(result.status, result.hold_id)

        await self.store.add(
            BotHold(
                hold_id=result.hold_id,
                conversation_id=conversation_id,
                product_id=package.product_id,
                booking_date=day,
                slot=slot,
                hold_type=hold_type,
                status=HoldStatus.ACTIVE,
                expires_at=result.expires_at,
                idempotency_key=idempotency_key,
            )
        )
        for old in existing:
            if old.hold_id != result.hold_id:
                await self.release(old.hold_id)
        return HoldOutcome("held", result.hold_id, result.expires_at, hold_type)

    async def release(self, hold_id: UUID, status: HoldStatus = HoldStatus.RELEASED) -> HoldStatus:
        try:
            final = await self.repo.release_hold(hold_id, status)
        except KeyError:
            final = HoldStatus.RELEASED
        if await self.store.get(hold_id):
            await self.store.set_status(hold_id, final)
        return final

    async def release_all(self, conversation_id: UUID) -> None:
        for h in await self.store.active_for_conversation(conversation_id):
            await self.release(h.hold_id)
