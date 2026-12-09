"""Hold jobs (spec §4.2, §8.5).

Every minute:
- payment hold unpaid at 90 min (30 min before it ends) → one payment reminder
- hold past its expiry → converted in the DB? confirm the booking; otherwise release it as
  'expired', tell the customer once, close the "ready for payment" alert
Every 2 minutes (backup for LISTEN hold_converted): ask the DB about each active payment hold.
On demand: a second customer asks for a slot held by a soft hold → nudge the holder once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from app.ai.tools import ToolDeps
from app.booking.holds import HoldService
from app.catalog import Catalog
from app.domain.enums import EscalationReason, HoldStatus, HoldType, Slot
from app.domain.time import KUWAIT_TZ
from app.logging import log
from app.owner.notify import CustomerNotifier
from app.owner.texts import (
    BOOKING_CONFIRMED,
    HOLD_EXPIRED,
    NUDGE,
    PAYMENT_REMINDER,
    SLOT_AR,
    SLOT_EN,
    WEEKDAYS_AR,
    lang,
)  # fmt: skip
from app.repositories.bot_holds import BotHold
from app.repositories.conversations import Conversation, ConversationStore

DepsProvider = Callable[[], Awaitable[ToolDeps]]


def describe(catalog: Catalog, hold: BotHold, language: str) -> dict[str, str]:
    package = catalog.by_product_id(hold.product_id)
    d = hold.booking_date
    if language == "en":
        name = package.name_en if package else hold.product_id
        when = f"{d:%A} {d.day}/{d.month} ({SLOT_EN[hold.slot]})"
    else:
        name = package.name_ar if package else hold.product_id
        when = f"{WEEKDAYS_AR[d.weekday()]} {d.day}/{d.month} {SLOT_AR[hold.slot]}"
    until = hold.expires_at.astimezone(KUWAIT_TZ).strftime("%H:%M")
    return {"package": name, "date": when, "until": until}


async def close_alerts(store: ConversationStore, conversation_id: UUID, reasons: set[str],
                       note: str, now: datetime) -> None:  # fmt: skip
    for a in await store.alerts_for(conversation_id, 50):
        if a.status == "open" and a.reason in reasons:
            await store.update_alert(a.id, status="resolved", owner_note=note,
                                     resolved_by="system", resolved_at=now)  # fmt: skip


def _name(conv: Conversation) -> str:
    return conv.customer_name or "عميلنا"


class ConversionHandler:
    """A paid order converted a WhatsApp hold into a booking: confirm it to the customer."""

    def __init__(self, deps: DepsProvider, store: ConversationStore, customers: CustomerNotifier,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:  # fmt: skip
        self.deps = deps
        self.store = store
        self.customers = customers
        self.clock = clock

    async def handle(self, hold_id: UUID, booking_id: Any = None) -> bool:
        """Idempotent: False when the hold is not the bot's or was already handled."""
        d = await self.deps()
        hold = await d.holds.get(hold_id)
        if hold is None or hold.status is HoldStatus.CONVERTED:
            return False
        await d.holds.set_status(hold_id, HoldStatus.CONVERTED)
        conv = await self.store.get(hold.conversation_id)
        if conv is None:
            return False
        fields: dict[str, Any] = {"stage": "confirmed"}
        if conv.active_hold_id == hold_id:
            fields["active_hold_id"] = None
        await self.store.set_fields(conv.id, **fields)
        now = self.clock()
        await close_alerts(self.store, conv.id, {
            EscalationReason.BOOKING_READY_FOR_PAYMENT.value,
            EscalationReason.PAYMENT_PROOF_RECEIVED.value}, "paid: booking created", now)  # fmt: skip
        info = describe(d.catalog, hold, conv.language)
        text = BOOKING_CONFIRMED[lang(conv.language)].format(**info)
        await self.customers.send(conv, text, "booking_confirmed", {
            "customer_name": _name(conv), "package": info["package"], "date": info["date"],
            "slot": SLOT_AR[hold.slot]})  # fmt: skip
        log.info("hold_converted", hold_id=str(hold_id), booking_id=str(booking_id),
                 conversation_id=str(conv.id))  # fmt: skip
        return True


class HoldJobs:
    def __init__(self, deps: DepsProvider, store: ConversationStore, customers: CustomerNotifier,
                 conversion: ConversionHandler,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:  # fmt: skip
        self.deps = deps
        self.store = store
        self.customers = customers
        self.conversion = conversion
        self.clock = clock

    async def run_once(self) -> dict[str, int]:
        d = await self.deps()
        now = self.clock()
        s = d.catalog.settings
        remind_before = timedelta(
            minutes=int(s.get("payment_hold_minutes", 120))
            - int(s.get("payment_reminder_minutes", 90))
        )
        counts = {"reminded": 0, "expired": 0, "converted": 0}
        for hold in await d.holds.list_active():
            try:
                if hold.expires_at <= now:
                    counts[await self._ended(d, hold, now)] += 1
                elif (hold.hold_type is HoldType.PAYMENT and hold.reminder_sent_at is None
                      and hold.expires_at - now <= remind_before):  # fmt: skip
                    await self._remind(d, hold, now)
                    counts["reminded"] += 1
            except Exception as exc:  # noqa: BLE001 - one bad hold must not stop the others
                log.exception("hold_job_failed", hold_id=str(hold.hold_id), error=str(exc))
        return counts

    async def _remind(self, d: ToolDeps, hold: BotHold, now: datetime) -> None:
        await d.holds.mark(hold.hold_id, reminder_sent_at=now)
        conv = await self.store.get(hold.conversation_id)
        if conv is None:
            return
        info = describe(d.catalog, hold, conv.language)
        await self.customers.send(conv, PAYMENT_REMINDER[lang(conv.language)].format(**info),
                                  "payment_reminder", {"customer_name": _name(conv),
                                  "package": info["package"], "date": info["date"]})  # fmt: skip

    async def _ended(self, d: ToolDeps, hold: BotHold, now: datetime) -> str:
        info_db = await d.booking.get_hold(hold.hold_id)
        if info_db is not None and info_db.status is HoldStatus.CONVERTED:
            await self.conversion.handle(hold.hold_id, info_db.converted_booking_id)
            return "converted"
        await HoldService(d.booking, d.holds, d.catalog, clock=self.clock).release(
            hold.hold_id, HoldStatus.EXPIRED
        )
        conv = await self.store.get(hold.conversation_id)
        if conv is None:
            return "expired"
        fields: dict[str, Any] = {}
        if conv.active_hold_id == hold.hold_id:
            fields["active_hold_id"] = None
        if conv.stage in ("awaiting_payment", "quoted"):
            fields["stage"] = "hold_expired"
        if fields:
            await self.store.set_fields(conv.id, **fields)
        await close_alerts(self.store, conv.id, {EscalationReason.BOOKING_READY_FOR_PAYMENT.value},
                           "hold expired before payment", now)  # fmt: skip
        info = describe(d.catalog, hold, conv.language)
        await self.customers.send(conv, HOLD_EXPIRED[lang(conv.language)].format(**info),
                                  "hold_expired", {"customer_name": _name(conv),
                                  "package": info["package"], "date": info["date"]})  # fmt: skip
        log.info("hold_expired", hold_id=str(hold.hold_id), conversation_id=str(conv.id))
        return "expired"

    async def backup_poll(self) -> int:
        """LISTEN can miss a notification (reconnects): ask the DB about active payment holds."""
        d = await self.deps()
        done = 0
        for hold in await d.holds.list_active():
            if hold.hold_type is not HoldType.PAYMENT:
                continue
            info = await d.booking.get_hold(hold.hold_id)
            if info is not None and info.status is HoldStatus.CONVERTED:
                done += await self.conversion.handle(hold.hold_id, info.converted_booking_id)
        return done

    async def nudge_holders(
        self, package_key: str, day: date, slot: Slot, asking: UUID, period_full: bool = False
    ) -> int:
        """Someone else asked for this slot: nudge customers holding it with a SOFT hold (once).

        Same package or its linked stand; for a full period, every soft hold in that slot."""
        d = await self.deps()
        package = d.catalog.packages.get(package_key)
        if package is None:
            return 0
        products = {package.product_id}
        linked = package.rules.get("linked_with")
        if linked and linked in d.catalog.packages:
            products.add(d.catalog.packages[linked].product_id)
        now = self.clock()
        sent = 0
        for hold in await d.holds.list_active():
            if (hold.conversation_id == asking or hold.hold_type is not HoldType.SOFT
                    or hold.nudge_sent_at or (hold.booking_date, hold.slot) != (day, slot)
                    or (not period_full and hold.product_id not in products)):  # fmt: skip
                continue
            await d.holds.mark(hold.hold_id, nudge_sent_at=now)
            conv = await self.store.get(hold.conversation_id)
            if conv is None:
                continue
            info = describe(d.catalog, hold, conv.language)
            if await self.customers.send(conv, NUDGE[lang(conv.language)].format(**info),
                                         inside_window_only=True):  # fmt: skip
                sent += 1
        return sent
