"""PostgresConversationStore / PostgresMediaStore against the local database."""

import random
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.enums import EscalationReason
from app.media.library import PostgresMediaStore
from app.repositories.conversations import PostgresConversationStore


@pytest.fixture
async def store(bot_engine):
    factory = async_sessionmaker(bot_engine)
    s = PostgresConversationStore(factory)
    s._phone = f"+9656{random.randint(1000000, 9999999)}"
    yield s
    async with factory() as sess, sess.begin():
        await sess.execute(text("delete from bot.conversations where phone = :p"), {"p": s._phone})


async def test_conversation_lifecycle(store):
    c = await store.get_or_create(store._phone, "سلوى")
    again = await store.get_or_create(store._phone, "Other Name")
    assert again.id == c.id and again.customer_name == "سلوى" and again.mode == "bot"
    await store.set_fields(c.id, mode="waiting_owner", stage="awaiting_payment",
                           booking_draft={"package": "stand_dafwa", "phrases": ["مبروك"]})  # fmt: skip
    got = await store.get(c.id)
    assert got.mode == "waiting_owner" and got.booking_draft["phrases"] == ["مبروك"]
    with pytest.raises(ValueError):
        await store.set_fields(c.id, phone="+1")


async def test_messages_dedupe_status_and_unanswered(store):
    c = await store.get_or_create(store._phone)
    t0 = datetime.now(UTC)
    wa = f"wamid.test.{random.random()}"
    first = await store.add_message(c.id, "in", "text", text="هلا", wa_message_id=wa, created_at=t0)
    assert first is not None
    assert await store.add_message(c.id, "in", "text", text="هلا", wa_message_id=wa) is None
    out = await store.add_message(c.id, "out", "text", text="أهلاً", wa_message_id=wa + ".out",
                                  wa_status="accepted", created_at=t0 + timedelta(seconds=1))  # fmt: skip
    draft = await store.add_message(
        c.id, "out", "text", text="draft", is_draft=True, created_at=t0 + timedelta(seconds=2)
    )
    second = await store.add_message(
        c.id, "in", "audio", wa_message_id=wa + ".2", created_at=t0 + timedelta(seconds=3)
    )
    await store.update_message(second.id, text="نص الصوت", local_file="/tmp/x.ogg")

    assert [m.text for m in await store.unanswered(c.id)] == ["نص الصوت"]  # drafts don't answer
    assert len(await store.recent_messages(c.id, 2)) == 2
    assert draft.is_draft

    assert await store.set_status_by_wa_id(out.wa_message_id, "read")
    assert await store.set_status_by_wa_id(
        out.wa_message_id, "delivered"
    )  # known, but no downgrade
    assert await store.set_status_by_wa_id(out.wa_message_id, "failed", [{"code": 131047}])
    assert not await store.set_status_by_wa_id("wamid.unknown", "read")
    status = [m for m in await store.recent_messages(c.id, 10) if m.id == out.id][0].wa_status
    assert status == "failed"


async def test_touch_and_pending_turns(store):
    c = await store.get_or_create(store._phone)
    now = datetime.now(UTC)
    await store.touch(c.id, customer_at=now)
    await store.touch(c.id, customer_at=now - timedelta(hours=1))  # never moves backwards
    assert (await store.get(c.id)).last_customer_msg_at == now
    assert c.id in await store.pending_turns(now - timedelta(minutes=5))
    await store.touch(c.id, bot_at=now + timedelta(seconds=1))
    assert c.id not in await store.pending_turns(now - timedelta(minutes=5))
    await store.touch(c.id, customer_at=now + timedelta(seconds=2))
    await store.set_fields(c.id, mode="human")
    assert c.id not in await store.pending_turns(now - timedelta(minutes=5))


async def test_alert(store, bot_engine):
    c = await store.get_or_create(store._phone)
    alert_id = await store.create_alert(
        c.id, EscalationReason.PAYMENT_PROOF_RECEIVED, "صورة إشعار", {"x": 1}
    )
    async with bot_engine.connect() as conn:
        row = (
            await conn.execute(
                text("select reason, blocking, status from bot.owner_alerts where id = :i"),
                {"i": alert_id},
            )
        ).one()
    assert tuple(row) == ("payment_proof_received", False, "open")


async def test_media_store(bot_engine):
    ms = PostgresMediaStore(async_sessionmaker(bot_engine))
    before = await ms.get("general_prices")
    assert before.file_name == "general_prices.jpg" and before.mime == "image/jpeg"
    now = datetime.now(UTC)
    try:
        await ms.set_uploaded("general_prices", "WA123", now)
        item = await ms.get("general_prices")
        assert item.wa_media_id == "WA123" and item.wa_media_uploaded_at == now
    finally:  # never leave a fake WhatsApp id behind: the bot would send it to customers
        async with async_sessionmaker(bot_engine)() as s, s.begin():
            await s.execute(
                text("update bot.media set wa_media_id = :w, wa_media_uploaded_at = :a "
                     "where id = 'general_prices'"),
                {"w": before.wa_media_id, "a": before.wa_media_uploaded_at},
            )  # fmt: skip
    assert await ms.get("nope") is None
