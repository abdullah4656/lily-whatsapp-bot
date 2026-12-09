from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest

from app.booking.availability import AvailabilityService
from app.booking.holds import HoldService
from app.catalog import Catalog
from app.domain.enums import HoldStatus, HoldType, Slot
from app.domain.time import KUWAIT_TZ
from app.repositories.bot_holds import InMemoryBotHoldStore
from app.repositories.fake_booking import FakeBlock, FakeBooking, FakeBookingRepository

M, E = Slot.MORNING, Slot.EVENING
DAY = date(2026, 12, 20)
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=KUWAIT_TZ)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cat():
    return Catalog.from_seed()


def services(cat, clock, **kw):
    repo = FakeBookingRepository(clock=clock, **kw)
    store = InMemoryBotHoldStore()
    return repo, AvailabilityService(repo, cat), HoldService(repo, store, cat, clock=clock), store


# ---- availability -------------------------------------------------------------
async def test_available(cat, clock):
    _, avail, _, _ = services(cat, clock)
    a = await avail.check("lily_cake", DAY, M)
    assert a.status == "available" and a.is_available


async def test_tawziat_always_owner(cat, clock):
    _, avail, _, _ = services(cat, clock)
    assert (await avail.check("stand_tawziat", DAY, M)).status == "needs_owner"


async def test_blocked_is_reported_as_unavailable(cat, clock):
    _, avail, _, _ = services(cat, clock, blocks=[FakeBlock(DAY, M, None)])
    out = (await avail.check("lily_cake", DAY, M)).to_tool_output()
    assert out["status"] == "unavailable" and "blocked" not in str(out)


async def test_booked_gives_alternatives_with_catalog_keys(cat, clock):
    _, avail, _, _ = services(
        cat,
        clock,
        bookings=[
            FakeBooking("product-8811194548421", DAY, M),
            FakeBooking("product-8811192189125", DAY, E),
        ],
    )
    a = await avail.check("stand_dafwa", DAY, M)
    assert a.status == "package_booked"  # linked_booked is not exposed
    assert {x.package for x in a.same_day_other_packages} == {
        "lily_cake",
        "ice_cream",
        "diyafa_mawj",
        "diyafa_rose",
    }
    assert "stand_tawziat" not in {x.package for x in a.same_day_other_packages}
    assert a.other_slot_free is True


async def test_period_full_and_under_24h(cat, clock):
    _, avail, _, _ = services(
        cat,
        clock,
        bookings=[FakeBooking("product-8811192189125", DAY, M), FakeBooking("new-product", DAY, M)],
    )
    assert (await avail.check("diyafa_rose", DAY, M)).status == "period_full"
    assert (
        await avail.check("diyafa_rose", NOW.date() + timedelta(days=1), M)
    ).status == "under_24h"


# ---- holds ----------------------------------------------------------------------
async def test_soft_hold_then_payment_upgrade_keeps_same_hold(cat, clock):
    repo, _, holds, store = services(cat, clock)
    conv = uuid4()
    soft = await holds.hold(conv, "+96550000000", "lily_cake", DAY, M, HoldType.SOFT)
    assert soft.held and soft.expires_at == NOW + timedelta(minutes=60)
    pay = await holds.hold(conv, "+96550000000", "lily_cake", DAY, M, HoldType.PAYMENT)
    assert pay.hold_id == soft.hold_id and pay.expires_at == NOW + timedelta(minutes=120)
    assert pay.hold_type is HoldType.PAYMENT
    assert (await store.get(soft.hold_id)).hold_type is HoldType.PAYMENT
    assert len(repo.holds) == 1


async def test_payment_hold_is_never_shortened_to_soft(cat, clock):
    _, _, holds, _ = services(cat, clock)
    conv = uuid4()
    await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.PAYMENT)
    again = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.SOFT)
    assert again.hold_type is HoldType.PAYMENT and again.expires_at == NOW + timedelta(minutes=120)


async def test_changing_slot_releases_the_old_hold(cat, clock):
    repo, _, holds, store = services(cat, clock)
    conv = uuid4()
    first = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.SOFT)
    second = await holds.hold(conv, "+965", "lily_cake", DAY, E, HoldType.SOFT)
    assert second.held and second.hold_id != first.hold_id
    assert repo.holds[first.hold_id].status is HoldStatus.RELEASED
    assert [h.hold_id for h in await store.active_for_conversation(conv)] == [second.hold_id]


async def test_failed_new_hold_keeps_the_old_one(cat, clock):
    repo, _, holds, store = services(cat, clock, bookings=[FakeBooking("new-product", DAY, E)])
    conv = uuid4()
    first = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.SOFT)
    refused = await holds.hold(conv, "+965", "ice_cream", DAY, E, HoldType.SOFT)
    assert refused.status == "package_booked"
    assert refused.to_tool_output() == {"status": "slot_taken", "reason": "package_booked"}
    assert (await holds.active_hold(conv)).hold_id == first.hold_id


async def test_expired_hold_is_recreated_on_payment(cat, clock):
    repo, _, holds, store = services(cat, clock)
    conv = uuid4()
    soft = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.SOFT)
    clock.now += timedelta(minutes=61)
    pay = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.PAYMENT)
    assert pay.held and pay.hold_id != soft.hold_id
    assert (await store.get(soft.hold_id)).status is HoldStatus.EXPIRED


async def test_second_customer_sees_slot_taken(cat, clock):
    _, avail, holds, _ = services(cat, clock)
    await holds.hold(uuid4(), "+965", "stand_naseem", DAY, M, HoldType.SOFT)
    a = await avail.check("stand_dafwa", DAY, M)
    assert a.status == "package_booked" and a.other_slot_free


async def test_owner_override_hold(cat, clock):
    _, _, holds, _ = services(
        cat,
        clock,
        bookings=[FakeBooking("product-8811192189125", DAY, M), FakeBooking("new-product", DAY, M)],
    )
    conv = uuid4()
    assert (
        await holds.hold(conv, "+965", "diyafa_rose", DAY, M, HoldType.PAYMENT)
    ).status == "period_full"
    assert (
        await holds.hold(
            conv, "+965", "diyafa_rose", DAY, M, HoldType.PAYMENT, capacity_override=True
        )
    ).held


async def test_release_all(cat, clock):
    repo, _, holds, _ = services(cat, clock)
    conv = uuid4()
    h = await holds.hold(conv, "+965", "lily_cake", DAY, M, HoldType.SOFT)
    await holds.release_all(conv)
    assert repo.holds[h.hold_id].status is HoldStatus.RELEASED
    assert await holds.active_hold(conv) is None


async def test_payment_hold_refused_when_payment_could_land_inside_24h(cat, clock):
    # Slot 2026-12-05 14:30; now 2026-12-04 10:00 → 28.5h ahead: soft hold is fine,
    # but a 120-min payment hold could end at 26.5h... still ≥ 24h → allowed.
    _, _, holds, _ = services(cat, clock)
    day = date(2026, 12, 5)
    assert (await holds.hold(uuid4(), "+965", "lily_cake", day, E, HoldType.PAYMENT)).held
    # Now 12:31 → slot is 25h59m ahead: soft hold allowed, payment hold would end at 23h59m.
    clock.now = datetime(2026, 12, 4, 12, 31, tzinfo=KUWAIT_TZ)
    assert (await holds.hold(uuid4(), "+965", "ice_cream", day, E, HoldType.SOFT)).held
    assert (
        await holds.hold(uuid4(), "+965", "diyafa_rose", day, E, HoldType.PAYMENT)
    ).status == "under_24h"
