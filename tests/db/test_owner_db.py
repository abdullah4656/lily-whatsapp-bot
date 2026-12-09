"""Phase 5 on real Postgres: owner-side store methods, and the order webhook's booking →
NOTIFY hold_converted → listener → the customer gets the confirmation."""

import asyncio
import os
import random
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import asyncpg
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.catalog import Catalog
from app.clients.whatsapp import FakeWhatsAppClient
from app.domain.enums import EscalationReason, HoldStatus, HoldType, Slot
from app.jobs.holds import ConversionHandler
from app.jobs.listener import HoldConversionListener
from app.media.library import InMemoryMediaStore, MediaLibrary
from app.owner.notify import CustomerNotifier
from app.repositories.booking import HoldRequest
from app.repositories.bot_holds import BotHold, PostgresBotHoldStore
from app.repositories.conversations import PostgresConversationStore
from app.repositories.postgres_booking import PostgresBookingRepository
from app.whatsapp.sender import Sender
from tests.db.conftest import BOT_URL

ADMIN_DSN = (os.getenv("TEST_ADMIN_DATABASE_URL") or "").replace("+asyncpg", "")


def phone() -> str:
    return f"+9655{random.randint(1000000, 9999999)}"


async def test_owner_store_methods(bot_engine):
    store = PostgresConversationStore(async_sessionmaker(bot_engine, expire_on_commit=False))
    conv = await store.get_or_create(phone(), "Salwa")
    other = await store.get_or_create(phone(), "Noura")
    await store.set_fields(other.id, role="gift_recipient", linked_conversation_id=conv.id)
    assert (await store.get(other.id)).linked_conversation_id == conv.id

    a = await store.create_alert(conv.id, EscalationReason.UNDER_24H, "باكر", {"x": 1})
    assert a in [x.id for x in await store.list_alerts("open", 1000)]
    now = datetime.now(UTC)
    await store.update_alert(a, status="approved", owner_note="تمام", resolved_by="wafaa",
                             resolved_at=now, owner_notified_at=now)  # fmt: skip
    got = await store.get_alert(a)
    assert (got.status, got.owner_note, got.payload) == ("approved", "تمام", {"x": 1})
    assert a not in [x.id for x in await store.list_alerts("open", 1000)]
    assert a in [x.id for x in await store.list_alerts(None, 1000)]

    draft = await store.add_message(
        conv.id, "out", "text", text="مسودة", is_draft=True, author="bot"
    )
    sent = await store.add_message(conv.id, "out", "text", text="يدوي", author="owner")
    assert (await store.get_message(sent.id)).author == "owner"
    assert draft.id in [m.id for m in await store.list_drafts(1000)]
    await store.add_feedback(sent.id, -1, "طويلة", "wafaa")
    assert await store.delete_draft(sent.id) is False  # only drafts can be deleted
    assert await store.delete_draft(draft.id) is True
    assert conv.id in [c.id for c in await store.list_conversations(500)]
    assert other.id in [c.id for c in await store.list_conversations(500, mode="bot")]


async def test_paid_order_notifies_and_confirms(bot_engine, tmp_path):
    sessions = async_sessionmaker(bot_engine, expire_on_commit=False)
    store = PostgresConversationStore(sessions)
    repo = PostgresBookingRepository(sessions)
    holds = PostgresBotHoldStore(sessions)
    catalog = Catalog.from_seed()
    catalog.settings["bot_mode"] = "auto"
    wa = FakeWhatsAppClient()
    sender = Sender(wa, store, MediaLibrary(InMemoryMediaStore(), wa, tmp_path))

    deps = SimpleNamespace(catalog=catalog, holds=holds, booking=repo)

    async def provide():
        return deps

    async def settings():
        return catalog.settings

    handler = ConversionHandler(provide, store, CustomerNotifier(sender, settings))
    conv = await store.get_or_create(phone(), "Salwa")
    await store.touch(conv.id, customer_at=datetime.now(UTC))
    day = date.today() + timedelta(days=random.randint(400, 20000))
    res = await repo.create_hold(HoldRequest("product-8811192189125", day, Slot.EVENING, HoldType.PAYMENT,
                                             120, conv.id, conv.phone))  # fmt: skip
    await holds.add(BotHold(res.hold_id, conv.id, "product-8811192189125", day, Slot.EVENING,
                            HoldType.PAYMENT, HoldStatus.ACTIVE, res.expires_at))  # fmt: skip
    await store.set_fields(conv.id, active_hold_id=res.hold_id, stage="awaiting_payment")

    done = asyncio.Event()

    async def on_converted(hold_id, booking_id):
        await handler.handle(hold_id, booking_id)
        done.set()

    listener = HoldConversionListener(BOT_URL, on_converted)
    listener.start()
    try:
        await asyncio.wait_for(listener.connected.wait(), 10)
        admin = await asyncpg.connect(ADMIN_DSN)
        try:  # the order webhook inserts the paid booking with the hold id
            await admin.execute(
                "insert into public.bookings (product_id, booking_date, slot, hold_id, source) "
                "values ($1, $2, 'evening', $3, 'whatsapp')",
                "product-8811192189125",
                day,
                res.hold_id,
            )
            await asyncio.wait_for(done.wait(), 10)
            await admin.execute("delete from public.bookings where booking_date = $1", day)
            await admin.execute("delete from public.booking_holds where booking_date = $1", day)
        finally:
            await admin.close()
    finally:
        await listener.stop()

    conv = await store.get(conv.id)
    assert conv.stage == "confirmed" and conv.active_hold_id is None
    assert "تم تأكيد حجز ضيافة ليلي كيك" in wa.sent[-1].payload["text"]
    assert (await holds.get(res.hold_id)).status.value == "converted"


async def test_owner_rules_store(bot_engine):
    from app.owner.rules import PostgresRuleStore

    store = PostgresRuleStore(async_sessionmaker(bot_engine, expire_on_commit=False))
    now = datetime.now(UTC)
    a = await store.add("pause_package", {"package": "ice_cream"}, "wafaa", None)
    b = await store.add("note", {"text": "تأخير"}, "wafaa", now + timedelta(hours=1))
    old = await store.add("note", {"text": "x"}, "wafaa", now - timedelta(seconds=1))
    ids = [r.id for r in await store.active(now)]
    assert a.id in ids and b.id in ids and old.id not in ids
    assert (await store.cancel(a.id, "owner", now)).cancelled_by == "owner"
    assert await store.cancel(a.id, "owner", now) is None
    assert await store.cancel(old.id, "owner", now) is None  # already ended
    assert a.id not in [r.id for r in await store.active(now)]
    assert [r.value for r in await store.recent(500) if r.id == b.id] == [{"text": "تأخير"}]
    await store.cancel(b.id, "test", now)


async def test_inbox_stats_queries_and_settings(bot_engine):
    from app.owner.bot_settings import PostgresBotSettingsStore
    from app.repositories.tool_logs import PostgresToolLogStore, ToolLog

    sessions = async_sessionmaker(bot_engine, expire_on_commit=False)
    since = datetime.now(UTC) - timedelta(seconds=5)
    logs = PostgresToolLogStore(sessions)
    turn = __import__("uuid").uuid4()
    await logs.add(ToolLog(None, turn, "model", {}, {"model": "claude-sonnet-5-5"}, 10,
                           {"input_tokens": 3, "output_tokens": 7}))  # fmt: skip
    usage = await logs.model_usage(since)
    assert ("claude-sonnet-5-5", {"input_tokens": 3, "output_tokens": 7}, turn) in usage
    counts = await PostgresBotHoldStore(sessions).status_counts(since - timedelta(days=3650))
    assert isinstance(counts, dict)

    store = PostgresBotSettingsStore(sessions)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        before = await admin.fetchval("select value::text from bot.settings where key = 'bot_mode'")
        await store.set("bot_mode", "auto")
        assert (
            await admin.fetchval("select value #>> '{}' from bot.settings where key = 'bot_mode'")
            == "auto"
        )
    finally:
        await admin.execute(
            "update bot.settings set value = $1::jsonb where key = 'bot_mode'", before
        )
        await admin.close()


async def test_get_many_conversations(bot_engine):
    store = PostgresConversationStore(async_sessionmaker(bot_engine, expire_on_commit=False))
    a = await store.get_or_create(phone(), "A")
    b = await store.get_or_create(phone(), "B")
    got = await store.get_many([a.id, b.id, a.id, __import__("uuid").uuid4()])
    assert set(got) == {a.id, b.id} and got[a.id].customer_name == "A"
    assert await store.get_many([]) == {}
