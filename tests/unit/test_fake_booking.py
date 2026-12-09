"""FakeBookingRepository must follow the same rules as enforce_booking_integrity() + holds."""

from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest

from app.domain.enums import HoldStatus, HoldType, Slot, SlotStatus
from app.domain.time import KUWAIT_TZ
from app.repositories.booking import HoldRequest, Product
from app.repositories.fake_booking import (
    FakeBlock,
    FakeBooking,
    FakeBookingRepository,
    default_products,
)

M, E = Slot.MORNING, Slot.EVENING
DAY = date(2026, 12, 10)
NASEEM, DAFWA, CAKE, ICE, MAWJ = (
    "product-8811194548421",
    "product-8811194319045",
    "product-8811192189125",
    "new-product",
    "product-8811191468229",
)


def repo(clock, **kw) -> FakeBookingRepository:
    return FakeBookingRepository(clock=clock, **kw)


def hold_req(product: str, day: date = DAY, slot: Slot = M, **kw) -> HoldRequest:
    base = dict(hold_type=HoldType.SOFT, minutes=60, conversation_id=uuid4(), phone="+96550000000")
    base.update(kw)
    return HoldRequest(product, day, slot, **base)


async def test_available(clock):
    assert await repo(clock).slot_status(CAKE, DAY, M) is SlotStatus.AVAILABLE


async def test_not_bookable_unknown_inactive_and_addon(clock):
    products = default_products() + [
        Product("addon", "Cups", None, None, False, True),
        Product("old", "Old", None, None, True, False),
    ]
    r = repo(clock, products=products)
    for pid in ("nope", "addon", "old"):
        assert await r.slot_status(pid, DAY, M) is SlotStatus.NOT_BOOKABLE


async def test_past(clock):
    assert await repo(clock).slot_status(CAKE, date(2026, 12, 3), E) is SlotStatus.PAST


@pytest.mark.parametrize(
    ("now", "day", "slot", "expected"),
    [
        # Slot start 06:30 / 14:30 Kuwait must be >= now + 24h
        (
            datetime(2026, 12, 4, 6, 30, tzinfo=KUWAIT_TZ),
            date(2026, 12, 5),
            M,
            SlotStatus.AVAILABLE,
        ),
        (
            datetime(2026, 12, 4, 6, 31, tzinfo=KUWAIT_TZ),
            date(2026, 12, 5),
            M,
            SlotStatus.UNDER_24H,
        ),
        (
            datetime(2026, 12, 4, 14, 31, tzinfo=KUWAIT_TZ),
            date(2026, 12, 5),
            E,
            SlotStatus.UNDER_24H,
        ),
        (
            datetime(2026, 12, 4, 10, 0, tzinfo=KUWAIT_TZ),
            date(2026, 12, 4),
            E,
            SlotStatus.UNDER_24H,
        ),
    ],
)
async def test_24h_rule(clock, now, day, slot, expected):
    clock.now = now
    assert await repo(clock).slot_status(CAKE, day, slot) is expected


async def test_blocks(clock):
    r = repo(clock, blocks=[FakeBlock(DAY, M, None), FakeBlock(DAY + timedelta(1), None, CAKE)])
    assert await r.slot_status(ICE, DAY, M) is SlotStatus.BLOCKED  # whole slot
    assert await r.slot_status(ICE, DAY, E) is SlotStatus.AVAILABLE
    assert await r.slot_status(CAKE, DAY + timedelta(1), E) is SlotStatus.BLOCKED  # 'all' day


async def test_block_on_naseem_closes_dafwa(clock):
    r = repo(clock, blocks=[FakeBlock(DAY, M, NASEEM)])
    assert await r.slot_status(DAFWA, DAY, M) is SlotStatus.BLOCKED


async def test_package_and_linked_booked(clock):
    r = repo(clock, bookings=[FakeBooking(NASEEM, DAY, M)])
    assert await r.slot_status(NASEEM, DAY, M) is SlotStatus.PACKAGE_BOOKED
    assert await r.slot_status(DAFWA, DAY, M) is SlotStatus.LINKED_BOOKED
    assert await r.slot_status(DAFWA, DAY, E) is SlotStatus.AVAILABLE


async def test_capacity_two_places(clock):
    r = repo(clock, bookings=[FakeBooking(CAKE, DAY, M), FakeBooking(ICE, DAY, M)])
    assert await r.slot_status(MAWJ, DAY, M) is SlotStatus.PERIOD_FULL


async def test_package_block_takes_a_place(clock):
    r = repo(clock, bookings=[FakeBooking(CAKE, DAY, M)], blocks=[FakeBlock(DAY, M, ICE)])
    assert await r.slot_status(MAWJ, DAY, M) is SlotStatus.PERIOD_FULL


async def test_pair_counts_once(clock):
    # Naseem booked + Dafwa blocked = one place → one more package fits.
    r = repo(clock, bookings=[FakeBooking(NASEEM, DAY, M)], blocks=[FakeBlock(DAY, M, DAFWA)])
    assert await r.slot_status(CAKE, DAY, M) is SlotStatus.AVAILABLE


async def test_hold_blocks_slot_and_linked(clock):
    r = repo(clock)
    res = await r.create_hold(hold_req(NASEEM))
    assert res.held
    assert await r.slot_status(NASEEM, DAY, M) is SlotStatus.PACKAGE_BOOKED
    assert await r.slot_status(DAFWA, DAY, M) is SlotStatus.LINKED_BOOKED


async def test_hold_plus_booking_is_full(clock):
    r = repo(clock, bookings=[FakeBooking(CAKE, DAY, M)])
    assert (await r.create_hold(hold_req(ICE))).held
    assert await r.slot_status(MAWJ, DAY, M) is SlotStatus.PERIOD_FULL


async def test_expired_hold_frees_slot(clock):
    r = repo(clock)
    await r.create_hold(hold_req(CAKE, minutes=60))
    clock.now += timedelta(minutes=61)
    assert await r.slot_status(CAKE, DAY, M) is SlotStatus.AVAILABLE


async def test_hold_refused_returns_status(clock):
    r = repo(clock, bookings=[FakeBooking(CAKE, DAY, M)])
    res = await r.create_hold(hold_req(CAKE))
    assert not res.held and res.status == "package_booked" and res.hold_id is None


async def test_override_allows_third_place(clock):
    r = repo(clock, bookings=[FakeBooking(CAKE, DAY, M), FakeBooking(ICE, DAY, M)])
    assert (await r.create_hold(hold_req(MAWJ))).status == "period_full"
    assert (await r.create_hold(hold_req(MAWJ, capacity_override=True))).held


async def test_override_does_not_bypass_other_rules(clock):
    r = repo(clock, bookings=[FakeBooking(NASEEM, DAY, M)])
    assert (await r.create_hold(hold_req(DAFWA, capacity_override=True))).status == "linked_booked"


async def test_idempotency_key_returns_same_hold(clock):
    r = repo(clock)
    a = await r.create_hold(hold_req(CAKE, idempotency_key="k1"))
    b = await r.create_hold(hold_req(CAKE, idempotency_key="k1"))
    assert a.hold_id == b.hold_id and len(r.holds) == 1


async def test_upgrade_soft_to_payment(clock):
    r = repo(clock)
    res = await r.create_hold(hold_req(CAKE))
    up = await r.upgrade_hold(res.hold_id, HoldType.PAYMENT, 120)
    assert up.held and up.expires_at == clock.now + timedelta(minutes=120)
    assert (await r.get_hold(res.hold_id)).status is HoldStatus.ACTIVE
    assert r.holds[res.hold_id].hold_type is HoldType.PAYMENT


async def test_upgrade_expired_hold_fails(clock):
    r = repo(clock)
    res = await r.create_hold(hold_req(CAKE, minutes=10))
    clock.now += timedelta(minutes=11)
    assert (await r.upgrade_hold(res.hold_id, HoldType.PAYMENT, 120)).status == "not_active"


async def test_release_and_converted_is_final(clock):
    r = repo(clock)
    a = await r.create_hold(hold_req(CAKE))
    assert await r.release_hold(a.hold_id, HoldStatus.RELEASED) is HoldStatus.RELEASED
    assert await r.slot_status(CAKE, DAY, M) is SlotStatus.AVAILABLE

    b = await r.create_hold(hold_req(ICE))
    booking_id = r.convert_hold(b.hold_id)
    assert await r.release_hold(b.hold_id, HoldStatus.EXPIRED) is HoldStatus.CONVERTED
    info = await r.get_hold(b.hold_id)
    assert info.status is HoldStatus.CONVERTED and info.converted_booking_id == booking_id


async def test_release_rejects_bad_status(clock):
    r = repo(clock)
    a = await r.create_hold(hold_req(CAKE))
    with pytest.raises(ValueError):
        await r.release_hold(a.hold_id, HoldStatus.CONVERTED)


async def test_alternatives(clock):
    r = repo(clock, bookings=[FakeBooking(NASEEM, DAY, M)])
    res = await r.check_availability(DAFWA, DAY, M, [NASEEM, DAFWA, CAKE])
    assert res.status is SlotStatus.LINKED_BOOKED
    alts = {(a.product_id, a.slot) for a in res.alternatives}
    assert alts == {(CAKE, M), (DAFWA, E)}
