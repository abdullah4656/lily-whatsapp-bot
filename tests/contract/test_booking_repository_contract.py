"""The same scenarios against FakeBookingRepository and PostgresBookingRepository.

The fake must behave like the SQL functions, or tests that use it would lie.
The postgres variant needs TEST_DATABASE_URL (see Makefile `test-db`).
"""

from __future__ import annotations

import os
import random
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.domain.enums import HoldStatus, HoldType, Slot, SlotStatus
from app.domain.time import now_kuwait
from app.repositories.booking import HoldRequest
from app.repositories.fake_booking import FakeBookingRepository
from app.repositories.postgres_booking import PostgresBookingRepository

NASEEM, DAFWA, CAKE, ICE = (
    "product-8811194548421",
    "product-8811194319045",
    "product-8811192189125",
    "new-product",
)
M, E = Slot.MORNING, Slot.EVENING
DB_URL = os.getenv("TEST_DATABASE_URL")


@pytest.fixture(params=["fake", pytest.param("postgres", marks=pytest.mark.db)])
async def repo(request):
    if request.param == "fake":
        yield FakeBookingRepository()
        return
    if not DB_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_async_engine(DB_URL, connect_args={"statement_cache_size": 0})
    yield PostgresBookingRepository(async_sessionmaker(engine))
    await engine.dispose()


@pytest.fixture
def day():
    return now_kuwait().date() + timedelta(days=random.randint(20000, 40000))


def req(product, day, slot=M, **kw):
    base = dict(hold_type=HoldType.SOFT, minutes=60, conversation_id=uuid4(), phone="+96550000000")
    base.update(kw)
    return HoldRequest(product, day, slot, **base)


async def test_products_and_zones(repo):
    products = {p.id: p for p in await repo.get_products()}
    assert products[NASEEM].linked_product_id == DAFWA
    assert products[DAFWA].linked_product_id == NASEEM
    zones = await repo.get_delivery_zones()
    assert zones and all(z.price > 0 for z in zones)


async def test_statuses(repo, day):
    assert await repo.slot_status(CAKE, day, M) is SlotStatus.AVAILABLE
    assert await repo.slot_status("nope", day, M) is SlotStatus.NOT_BOOKABLE
    today = now_kuwait().date()
    assert await repo.slot_status(CAKE, today - timedelta(days=1), M) is SlotStatus.PAST
    assert await repo.slot_status(CAKE, today, E) is SlotStatus.UNDER_24H


async def test_hold_lifecycle(repo, day):
    held = await repo.create_hold(req(NASEEM, day))
    assert held.held and held.hold_id and held.expires_at
    try:
        assert await repo.slot_status(NASEEM, day, M) is SlotStatus.PACKAGE_BOOKED
        assert await repo.slot_status(DAFWA, day, M) is SlotStatus.LINKED_BOOKED
        refused = await repo.create_hold(req(DAFWA, day))
        assert refused.status == "linked_booked" and refused.hold_id is None

        up = await repo.upgrade_hold(held.hold_id, HoldType.PAYMENT, 120)
        assert up.held and up.expires_at > held.expires_at
        info = await repo.get_hold(held.hold_id)
        assert info.status is HoldStatus.ACTIVE and info.converted_booking_id is None
    finally:
        assert await repo.release_hold(held.hold_id, HoldStatus.RELEASED) is HoldStatus.RELEASED
    assert await repo.slot_status(DAFWA, day, M) is SlotStatus.AVAILABLE
    assert (await repo.upgrade_hold(held.hold_id, HoldType.PAYMENT, 120)).status == "not_active"
    assert (await repo.get_hold(held.hold_id)).status is HoldStatus.RELEASED
    assert await repo.get_hold(uuid4()) is None


async def test_capacity_and_alternatives(repo, day):
    a = await repo.create_hold(req(CAKE, day))
    b = await repo.create_hold(req(ICE, day))
    try:
        res = await repo.check_availability(NASEEM, day, M, [NASEEM, DAFWA, CAKE])
        assert res.status is SlotStatus.PERIOD_FULL
        assert {(x.product_id, x.slot) for x in res.alternatives} == {(NASEEM, E)}
        assert (await repo.create_hold(req(NASEEM, day, capacity_override=True))).held
    finally:
        for h in (a, b):
            await repo.release_hold(h.hold_id, HoldStatus.RELEASED)


async def test_idempotency(repo, day):
    key = f"contract-{uuid4()}"
    a = await repo.create_hold(req(CAKE, day, idempotency_key=key))
    b = await repo.create_hold(req(CAKE, day, idempotency_key=key))
    assert a.hold_id == b.hold_id
    await repo.release_hold(a.hold_id, HoldStatus.RELEASED)
    c = await repo.create_hold(req(CAKE, day, idempotency_key=key))
    assert c.status == "idempotency_key_used" and c.hold_id == a.hold_id


async def test_release_unknown_hold(repo):
    with pytest.raises(KeyError):
        await repo.release_hold(uuid4(), HoldStatus.EXPIRED)
