"""Phase 2 services against the real database (lily_bot)."""

import random
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.booking.availability import AvailabilityService
from app.booking.holds import HoldService
from app.catalog import load_catalog
from app.domain.enums import HoldStatus, HoldType, Slot
from app.domain.time import now_kuwait
from app.pricing.delivery import DeliveryMatcher
from app.pricing.sync_area_aliases import sync
from app.repositories.bot_holds import PostgresBotHoldStore
from app.repositories.postgres_booking import PostgresBookingRepository
from tests.db.conftest import BOT_URL


async def test_catalog_and_aliases_from_db(bot_engine):
    report = await sync(BOT_URL)
    assert report["zones"] == 131 and report["aliases"] > 131
    factory = async_sessionmaker(bot_engine)
    async with factory() as s:
        cat = await load_catalog(s)
    assert set(cat.packages) >= {"stand_naseem", "stand_dafwa", "ice_cream", "stand_tawziat"}
    assert cat.setting("soft_hold_minutes") == 60
    assert "flavour_split" in cat.package("ice_cream").required_fields
    zones = await PostgresBookingRepository(factory).get_delivery_zones()
    matcher = DeliveryMatcher(zones, cat.area_aliases)
    assert matcher.match("Salmiya").area == "السالمية"


async def test_hold_service_end_to_end(bot_engine):
    factory = async_sessionmaker(bot_engine)
    async with factory() as s:
        cat = await load_catalog(s)
    repo = PostgresBookingRepository(factory)
    store = PostgresBotHoldStore(factory)
    holds, avail = HoldService(repo, store, cat), AvailabilityService(repo, cat)
    day = now_kuwait().date() + timedelta(days=random.randint(41000, 60000))
    phone = f"+9655{random.randint(1000000, 9999999)}"

    async with factory() as s, s.begin():
        conv = await s.scalar(
            text("insert into bot.conversations (phone) values (:p) returning id"), {"p": phone}
        )
    try:
        soft = await holds.hold(conv, phone, "stand_naseem", day, Slot.MORNING, HoldType.SOFT)
        assert soft.held
        assert (await avail.check("stand_dafwa", day, Slot.MORNING)).status == "package_booked"

        pay = await holds.hold(conv, phone, "stand_naseem", day, Slot.MORNING, HoldType.PAYMENT)
        assert pay.hold_id == soft.hold_id and pay.hold_type is HoldType.PAYMENT
        local = await store.get(soft.hold_id)
        assert local.hold_type is HoldType.PAYMENT and local.status is HoldStatus.ACTIVE

        moved = await holds.hold(conv, phone, "stand_naseem", day, Slot.EVENING, HoldType.SOFT)
        assert moved.held and moved.hold_id != soft.hold_id
        assert (await store.get(soft.hold_id)).status is HoldStatus.RELEASED
        assert (await repo.get_hold(soft.hold_id)).status is HoldStatus.RELEASED
        assert (await avail.check("stand_dafwa", day, Slot.MORNING)).status == "available"
    finally:
        await holds.release_all(conv)
        async with factory() as s, s.begin():
            await s.execute(text("delete from bot.conversations where id = :c"), {"c": conv})
