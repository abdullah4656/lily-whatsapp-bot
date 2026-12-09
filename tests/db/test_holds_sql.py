"""SQL tests for sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql (spec §11, §14.3).

Admin (postgres) plays the website / order webhook / admin panel; lily_bot plays the bot.
Each test uses its own far-future date and cleans up after itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import uuid
from datetime import date, timedelta

import asyncpg
import pytest

from app.domain.time import now_kuwait

NASEEM, DAFWA, CAKE, ICE, MAWJ = (
    "product-8811194548421",
    "product-8811194319045",
    "product-8811192189125",
    "new-product",
    "product-8811191468229",
)
MSG = {
    "addon": "This product is an add-on and cannot be booked for a slot",
    "past": "Past-date bookings are not allowed",
    "under_24h": "Bookings must be at least 24 hours in advance",
    "blocked": "This slot is blocked by the admin",
    "package": "This product is already booked for that date and slot",
    "linked": "Linked product is already booked for that date and slot",
    "full": "This slot has reached the daily capacity of 2 bookings",
}


def _dsn(url: str | None) -> str | None:
    return url.replace("+asyncpg", "") if url else None


ADMIN_DSN = _dsn(os.getenv("TEST_ADMIN_DATABASE_URL"))
BOT_DSN = _dsn(os.getenv("TEST_DATABASE_URL"))
pytestmark = pytest.mark.skipif(not ADMIN_DSN, reason="TEST_ADMIN_DATABASE_URL not set")


@pytest.fixture
async def admin():
    conn = await asyncpg.connect(ADMIN_DSN)
    yield conn
    await conn.close()


@pytest.fixture
async def bot():
    conn = await asyncpg.connect(BOT_DSN)
    yield conn
    await conn.close()


@pytest.fixture
async def day(admin):
    d = now_kuwait().date() + timedelta(days=random.randint(400, 20000))
    yield d
    await admin.execute("delete from public.bookings where booking_date = $1", d)
    await admin.execute("delete from public.booking_holds where booking_date = $1", d)
    await admin.execute("delete from public.blocked_slots where block_date = $1", d)


async def status(conn, product: str, d: date, slot: str = "morning", **kw) -> str:
    if kw:
        return await conn.fetchval(
            "select public.slot_status($1, $2, $3, $4, $5)",
            product,
            d,
            slot,
            kw.get("exclude_hold"),
            kw.get("allow_over", False),
        )
    return await conn.fetchval("select public.slot_status($1, $2, $3)", product, d, slot)


async def hold(
    conn, product: str, d: date, slot="morning", kind="soft", minutes=60, override=False, key=None
) -> dict:
    raw = await conn.fetchval(
        "select public.create_booking_hold($1, $2, $3, $4, $5, $6, $7, $8, $9)",
        product,
        d,
        slot,
        uuid.uuid4(),
        "+96550000000",
        kind,
        minutes,
        override,
        key,
    )
    return json.loads(raw)


async def book(admin, product: str, d: date, slot="morning", hold_id=None) -> uuid.UUID:
    return await admin.fetchval(
        "insert into public.bookings (product_id, booking_date, slot, hold_id, source) "
        "values ($1, $2, $3, $4, $5) returning id",
        product,
        d,
        slot,
        hold_id,
        "whatsapp" if hold_id else "website",
    )


async def hold_row(admin, hold_id) -> asyncpg.Record:
    return await admin.fetchrow(
        "select * from public.booking_holds where id = $1", uuid.UUID(str(hold_id))
    )


# ---- slot_status: every branch --------------------------------------------
async def test_available(bot, day):
    assert await status(bot, CAKE, day) == "available"


async def test_not_bookable(admin, bot, day):
    await admin.execute(
        "insert into public.products (id, name, is_bookable, is_active) values "
        "('test-addon', 'addon', false, true), ('test-inactive', 'old', true, false) on conflict do nothing"
    )
    try:
        assert await status(bot, "test-addon", day) == "not_bookable"
        assert await status(bot, "test-inactive", day) == "not_bookable"
        assert await status(bot, "no-such-product", day) == "not_bookable"
        assert await status(bot, CAKE, day, "afternoon") == "not_bookable"
        # the trigger keeps today's behaviour for inactive products (p_check_active = false)
        assert (
            await admin.fetchval(
                "select public.slot_status('test-inactive', $1, 'morning', null, false, false)", day
            )
            == "available"
        )
    finally:
        await admin.execute(
            "delete from public.products where id in ('test-addon', 'test-inactive')"
        )


async def test_past_and_under_24h(bot):
    today = now_kuwait().date()
    assert await status(bot, CAKE, today - timedelta(days=1)) == "past"
    assert await status(bot, CAKE, today, "evening") == "under_24h"


async def test_blocked_whole_slot_package_and_linked(admin, bot, day):
    await admin.execute(
        "insert into public.blocked_slots (block_date, slot) values ($1, 'morning')", day
    )
    assert await status(bot, ICE, day, "morning") == "blocked"
    assert await status(bot, ICE, day, "evening") == "available"
    await admin.execute(
        "insert into public.blocked_slots (block_date, slot, product_id) values ($1, 'all', $2)",
        day,
        NASEEM,
    )
    assert await status(bot, DAFWA, day, "evening") == "blocked"


async def test_package_linked_and_full(admin, bot, day):
    await book(admin, NASEEM, day)
    assert await status(bot, NASEEM, day) == "package_booked"
    assert await status(bot, DAFWA, day) == "linked_booked"
    await book(admin, CAKE, day)
    assert await status(bot, ICE, day) == "period_full"


# ---- holds and the website --------------------------------------------------
async def test_naseem_hold_blocks_dafwa_and_shows_in_booking_slots(admin, bot, day):
    h = await hold(bot, NASEEM, day)
    assert h["status"] == "held"
    assert await status(bot, DAFWA, day) == "linked_booked"
    rows = await admin.fetch(
        "select product_id from public.booking_slots where booking_date = $1", day
    )
    assert [r["product_id"] for r in rows] == [NASEEM]
    with pytest.raises(asyncpg.RaiseError, match=MSG["linked"]):
        await book(admin, DAFWA, day)  # a website order for Dafwa is refused


async def test_hold_plus_booking_is_full(admin, bot, day):
    assert (await hold(bot, CAKE, day))["status"] == "held"
    await book(admin, ICE, day)
    assert await status(bot, MAWJ, day) == "period_full"
    assert (
        await admin.fetchval(
            "select count(*) from public.booking_slots where booking_date = $1", day
        )
        == 2
    )
    with pytest.raises(asyncpg.RaiseError, match=MSG["full"]):
        await book(admin, MAWJ, day)


async def test_expired_hold_frees_slot(admin, bot, day):
    h = await hold(bot, CAKE, day)
    await admin.execute(
        "update public.booking_holds set expires_at = now() - interval '1 minute' where id = $1",
        uuid.UUID(h["hold_id"]),
    )
    assert await status(bot, CAKE, day) == "available"
    assert (
        await admin.fetchval(
            "select count(*) from public.booking_slots where booking_date = $1", day
        )
        == 0
    )
    info = json.loads(
        await bot.fetchval("select public.get_booking_hold($1)", uuid.UUID(h["hold_id"]))
    )
    assert info["status"] == "expired"


async def test_hold_refused_returns_status(admin, bot, day):
    await book(admin, CAKE, day)
    assert await hold(bot, CAKE, day) == {"status": "package_booked"}


async def test_converting_booking_ignores_its_own_hold(admin, bot, day):
    h = await hold(bot, CAKE, day, kind="payment", minutes=120)
    booking_id = await book(admin, CAKE, day, hold_id=uuid.UUID(h["hold_id"]))
    row = await hold_row(admin, h["hold_id"])
    assert row["status"] == "converted" and row["converted_booking_id"] == booking_id
    assert (
        await admin.fetchval("select source from public.bookings where id = $1", booking_id)
        == "whatsapp"
    )


async def test_payment_after_expiry_still_converts_if_slot_free(admin, bot, day):
    h = await hold(bot, CAKE, day, kind="payment")
    await bot.fetchval("select public.release_booking_hold($1, 'expired')", uuid.UUID(h["hold_id"]))
    await book(admin, CAKE, day, hold_id=uuid.UUID(h["hold_id"]))
    assert (await hold_row(admin, h["hold_id"]))["status"] == "converted"


async def test_hold_id_of_another_package_gives_no_bypass(admin, bot, day):
    h = await hold(bot, CAKE, day)
    hid = uuid.UUID(h["hold_id"])
    # someone else's hold id on a website order for the held package: still refused
    other = await hold(bot, ICE, day)
    with pytest.raises(asyncpg.RaiseError, match=MSG["package"]):
        await book(admin, CAKE, day, hold_id=uuid.UUID(other["hold_id"]))
    # a mismatched hold id is cleared and does not convert the hold
    await admin.execute(
        "delete from public.booking_holds where id = $1", uuid.UUID(other["hold_id"])
    )
    bid = await book(admin, ICE, day, hold_id=hid)
    assert await admin.fetchval("select hold_id from public.bookings where id = $1", bid) is None
    assert (await hold_row(admin, hid))["status"] == "active"


async def test_override_allows_a_third_place(admin, bot, day):
    await book(admin, CAKE, day)
    await book(admin, ICE, day)
    assert await hold(bot, MAWJ, day) == {"status": "period_full"}
    h = await hold(bot, MAWJ, day, kind="payment", override=True)
    assert h["status"] == "held"
    await book(admin, MAWJ, day, hold_id=uuid.UUID(h["hold_id"]))
    assert (
        await admin.fetchval(
            "select count(*) from public.bookings where booking_date = $1 and is_active", day
        )
        == 3
    )


async def test_override_does_not_bypass_linked_rule(admin, bot, day):
    await book(admin, NASEEM, day)
    assert await hold(bot, DAFWA, day, override=True) == {"status": "linked_booked"}


async def test_two_concurrent_holds_one_wins(day):
    a = await asyncpg.connect(BOT_DSN)
    b = await asyncpg.connect(BOT_DSN)
    try:
        tx = a.transaction()
        await tx.start()
        first = await hold(a, CAKE, day)  # holds the (date, slot) advisory lock until commit
        second_task = asyncio.create_task(hold(b, CAKE, day))
        await asyncio.sleep(0.3)
        assert not second_task.done()  # waiting for the lock
        await tx.commit()
        second = await asyncio.wait_for(second_task, 5)
    finally:
        await a.close()
        await b.close()
    assert first["status"] == "held"
    assert second == {"status": "package_booked"}


# ---- trigger messages unchanged ---------------------------------------------
async def test_trigger_messages_unchanged(admin, day):
    today = now_kuwait().date()
    await admin.execute(
        "insert into public.products (id, name, is_bookable) values ('test-addon2', 'addon', false) on conflict do nothing"
    )
    try:
        with pytest.raises(asyncpg.RaiseError, match=MSG["addon"]):
            await book(admin, "test-addon2", day)
    finally:
        await admin.execute("delete from public.products where id = 'test-addon2'")
    with pytest.raises(asyncpg.RaiseError, match=MSG["past"]):
        await book(admin, CAKE, today - timedelta(days=1))
    with pytest.raises(asyncpg.RaiseError, match=MSG["under_24h"]):
        await book(admin, CAKE, today, "evening")
    await admin.execute(
        "insert into public.blocked_slots (block_date, slot) values ($1, 'evening')", day
    )
    with pytest.raises(asyncpg.RaiseError, match=MSG["blocked"]):
        await book(admin, CAKE, day, "evening")
    await book(admin, NASEEM, day)
    with pytest.raises(asyncpg.RaiseError, match=MSG["package"]):
        await book(admin, NASEEM, day)
    with pytest.raises(asyncpg.RaiseError, match=MSG["linked"]):
        await book(admin, DAFWA, day)
    await book(admin, CAKE, day)
    with pytest.raises(asyncpg.RaiseError, match=MSG["full"]):
        await book(admin, ICE, day)


async def test_trigger_update_paths(admin, day):
    a = await book(admin, CAKE, day)
    await book(admin, ICE, day)
    # editing without moving is always fine
    await admin.execute("update public.bookings set notes = 'x' where id = $1", a)
    # moving within a full slot to a free package: excludes itself from the count
    await admin.execute("update public.bookings set product_id = $2 where id = $1", a, MAWJ)
    # cancelling frees the place
    await admin.execute("update public.bookings set is_active = false where id = $1", a)
    await book(admin, CAKE, day)


# ---- upgrade / release / get / idempotency ---------------------------------
async def test_upgrade_soft_to_payment(admin, bot, day):
    h = await hold(bot, CAKE, day, minutes=5)
    up = json.loads(
        await bot.fetchval(
            "select public.upgrade_booking_hold($1, 'payment', 120)", uuid.UUID(h["hold_id"])
        )
    )
    assert up["status"] == "held"
    row = await hold_row(admin, h["hold_id"])
    assert row["hold_type"] == "payment" and row["expires_at"] > row["created_at"] + timedelta(
        minutes=100
    )


async def test_upgrade_expired_or_released_is_not_active(admin, bot, day):
    h = await hold(bot, CAKE, day)
    hid = uuid.UUID(h["hold_id"])
    await bot.fetchval("select public.release_booking_hold($1, 'released')", hid)
    up = json.loads(
        await bot.fetchval("select public.upgrade_booking_hold($1, 'payment', 120)", hid)
    )
    assert up["status"] == "not_active"
    missing = json.loads(
        await bot.fetchval("select public.upgrade_booking_hold($1, 'payment', 120)", uuid.uuid4())
    )
    assert missing["status"] == "not_active"


async def test_release(admin, bot, day):
    h = await hold(bot, CAKE, day)
    hid = uuid.UUID(h["hold_id"])
    assert json.loads(
        await bot.fetchval("select public.release_booking_hold($1, 'released')", hid)
    ) == {"status": "released"}
    assert await status(bot, CAKE, day) == "available"
    assert json.loads(
        await bot.fetchval("select public.release_booking_hold($1, 'expired')", hid)
    ) == {"status": "released"}
    assert json.loads(
        await bot.fetchval("select public.release_booking_hold($1, 'expired')", uuid.uuid4())
    ) == {"status": "not_found"}
    with pytest.raises(asyncpg.RaiseError, match="release status"):
        await bot.fetchval("select public.release_booking_hold($1, 'converted')", hid)


async def test_release_never_touches_converted(admin, bot, day):
    h = await hold(bot, CAKE, day)
    hid = uuid.UUID(h["hold_id"])
    await book(admin, CAKE, day, hold_id=hid)
    assert json.loads(
        await bot.fetchval("select public.release_booking_hold($1, 'expired')", hid)
    ) == {"status": "converted"}


async def test_idempotency_key(bot, day):
    key = f"test-{uuid.uuid4()}"
    a = await hold(bot, CAKE, day, key=key)
    b = await hold(bot, CAKE, day, key=key)
    assert a["hold_id"] == b["hold_id"]
    await bot.fetchval(
        "select public.release_booking_hold($1, 'released')", uuid.UUID(a["hold_id"])
    )
    c = await hold(bot, CAKE, day, key=key)
    assert c["status"] == "idempotency_key_used"


async def test_bad_hold_arguments(bot, day):
    with pytest.raises(asyncpg.RaiseError, match="hold type"):
        await hold(bot, CAKE, day, kind="forever")
    with pytest.raises(asyncpg.RaiseError, match="hold minutes"):
        await hold(bot, CAKE, day, minutes=0)


# ---- NOTIFY ------------------------------------------------------------------
async def test_notify_hold_converted(admin, bot, day):
    listener = await asyncpg.connect(BOT_DSN)
    received: asyncio.Queue[str] = asyncio.Queue()
    await listener.add_listener("hold_converted", lambda *args: received.put_nowait(args[3]))
    try:
        h = await hold(bot, CAKE, day)
        booking_id = await book(admin, CAKE, day, hold_id=uuid.UUID(h["hold_id"]))
        payload = json.loads(await asyncio.wait_for(received.get(), 5))
        assert payload == {"hold_id": h["hold_id"], "booking_id": str(booking_id)}
    finally:
        await listener.close()


# ---- permissions -------------------------------------------------------------
async def test_bot_cannot_touch_holds_table_directly(bot):
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await bot.fetch("select * from public.booking_holds limit 1")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
async def test_public_roles_cannot_call_hold_functions(admin, role, day):
    async with admin.transaction():
        await admin.execute(f"set local role {role}")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await admin.fetchval("select public.slot_status($1, $2, 'morning')", CAKE, day)
    async with admin.transaction():
        await admin.execute(f"set local role {role}")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await admin.fetchval(
                "select public.create_booking_hold($1, $2, 'morning', null, null, 'soft', 60)",
                CAKE,
                day,
            )


async def test_website_view_still_readable_by_anon(admin, bot, day):
    await hold(bot, CAKE, day)
    async with admin.transaction():
        await admin.execute("set local role anon")
        assert (
            await admin.fetchval(
                "select count(*) from public.booking_slots where booking_date = $1", day
            )
            == 1
        )
