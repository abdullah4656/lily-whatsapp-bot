"""In-memory BookingRepository for tests and USE_FAKE_CLIENTS=true.

It mirrors enforce_booking_integrity() as of supabase-migration-2026-11-blocks-capacity.sql,
plus WhatsApp holds (spec §3.1), in the same order:
not_bookable → past → under_24h → blocked → package_booked → linked_booked → period_full → available.

- blocked: a block with no product closes the slot; a package block closes that package AND its
  linked stand. Block slot None / 'all' = both slots.
- package_booked / linked_booked: active bookings or active holds.
- period_full: 2 places per (date, slot). Places = bookings + package blocks + active holds,
  keyed by COALESCE(LEAST(id, linked_product_id), id), so a Naseem/Dafwa pair is one place.
- Inactive products are treated as not_bookable (the bot must never offer them; the trigger
  itself only checks is_bookable).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from app.domain.enums import HoldStatus, HoldType, Slot, SlotStatus
from app.domain.time import KUWAIT_TZ, is_under_24h, now_kuwait
from app.repositories.booking import (
    BookingRepository,
    DeliveryZone,
    HoldInfo,
    HoldRequest,
    HoldResult,
    Product,
)

CAPACITY_PER_SLOT = 2


@dataclass
class _Hold:
    id: UUID
    product_id: str
    day: date
    slot: Slot
    hold_type: HoldType
    status: HoldStatus
    expires_at: datetime
    capacity_override: bool
    idempotency_key: str | None
    converted_booking_id: UUID | None = None


@dataclass(frozen=True)
class FakeBooking:
    product_id: str
    day: date
    slot: Slot


@dataclass(frozen=True)
class FakeBlock:
    """Mirrors public.blocked_slots. slot=None means the whole day ('all').
    product_id=None closes the slot for everyone; otherwise one package (uses a place)."""

    day: date
    slot: Slot | None = None
    product_id: str | None = None

    def covers(self, day: date, slot: Slot) -> bool:
        return self.day == day and (self.slot is None or self.slot == slot)


NASEEM_SHOPIFY_ID = "8811194548421"
DAFWA_SHOPIFY_ID = "8811194319045"


def default_products() -> list[Product]:
    """The bookable packages with their real products.id / Shopify ids (live export 2026-12-06)."""
    return [
        Product(
            "product-8811194548421",
            "Stand Naseem",
            NASEEM_SHOPIFY_ID,
            "product-8811194319045",
            True,
            True,
        ),
        Product(
            "product-8811194319045",
            "Stand Dafwa",
            DAFWA_SHOPIFY_ID,
            "product-8811194548421",
            True,
            True,
        ),
        Product("product-8811192189125", "Lily Cake Catering", "8811192189125", None, True, True),
        Product("new-product", "Ice Cream Catering", "8845178962117", None, True, True),
        Product("product-8811191468229", "Diyafa Mawj", "8811191468229", None, True, True),
        Product("product-8810741563589", "Diyafa Rose", "8810741563589", None, True, True),
        Product("product-8811195007173", "Stand Tawziat", "8811195007173", None, True, True),
    ]


def default_zones() -> list[DeliveryZone]:
    return [
        DeliveryZone(
            "00000000-0000-0000-0000-000000000107", "محافظة حولي", "السالمية", Decimal("3")
        ),
        DeliveryZone(
            "00000000-0000-0000-0000-000000000053", "محافظة الجهراء", "المطلاع", Decimal("5")
        ),
        DeliveryZone(
            "00000000-0000-0000-0000-000000000032", "محافظة الأحمدي", "صباح الأحمد 1", Decimal("7")
        ),
        DeliveryZone(
            "00000000-0000-0000-0000-000000000038", "محافظة الأحمدي", "الخيران", Decimal("10")
        ),
    ]


class FakeBookingRepository(BookingRepository):
    def __init__(
        self,
        products: Iterable[Product] | None = None,
        zones: Iterable[DeliveryZone] | None = None,
        bookings: Iterable[FakeBooking] = (),
        blocks: Iterable[FakeBlock] = (),
        clock: Callable[[], datetime] = now_kuwait,
    ) -> None:
        self.products = {
            p.id: p for p in (products if products is not None else default_products())
        }
        self.zones = list(zones if zones is not None else default_zones())
        self.bookings = list(bookings)
        self.blocks = list(blocks)
        self.clock = clock
        self.holds: dict[UUID, _Hold] = {}

    # ---- reads -------------------------------------------------------------
    async def get_products(self) -> list[Product]:
        return list(self.products.values())

    async def get_delivery_zones(self) -> list[DeliveryZone]:
        return list(self.zones)

    # ---- rules -------------------------------------------------------------
    def _active_holds(self, exclude: UUID | None = None) -> list[_Hold]:
        now = self.clock()
        return [
            h
            for h in self.holds.values()
            if h.status is HoldStatus.ACTIVE and h.expires_at > now and h.id != exclude
        ]

    def _taken(self, product_id: str, day: date, slot: Slot, exclude: UUID | None) -> bool:
        if any(
            b.product_id == product_id and b.day == day and b.slot == slot for b in self.bookings
        ):
            return True
        return any(
            h.product_id == product_id and h.day == day and h.slot == slot
            for h in self._active_holds(exclude)
        )

    def _place_key(self, product_id: str) -> str:
        linked = (
            self.products[product_id].linked_product_id if product_id in self.products else None
        )
        return min(product_id, linked) if linked else product_id

    def _places_used(self, day: date, slot: Slot, exclude: UUID | None) -> int:
        used = {
            self._place_key(b.product_id) for b in self.bookings if (b.day, b.slot) == (day, slot)
        }
        used |= {
            self._place_key(b.product_id)
            for b in self.blocks
            if b.product_id and b.covers(day, slot)
        }
        used |= {
            self._place_key(h.product_id)
            for h in self._active_holds(exclude)
            if (h.day, h.slot) == (day, slot)
        }
        return len(used)

    def _status(
        self,
        product_id: str,
        day: date,
        slot: Slot,
        exclude: UUID | None = None,
        allow_over_capacity: bool = False,
    ) -> SlotStatus:
        product = self.products.get(product_id)
        if product is None or not product.is_bookable or not product.is_active:
            return SlotStatus.NOT_BOOKABLE
        now = self.clock()
        if day < now.astimezone(KUWAIT_TZ).date():
            return SlotStatus.PAST
        if is_under_24h(day, slot, now):
            return SlotStatus.UNDER_24H
        closing = {None, product_id, product.linked_product_id}
        if any(b.covers(day, slot) and b.product_id in closing for b in self.blocks):
            return SlotStatus.BLOCKED
        if self._taken(product_id, day, slot, exclude):
            return SlotStatus.PACKAGE_BOOKED
        if product.linked_product_id and self._taken(product.linked_product_id, day, slot, exclude):
            return SlotStatus.LINKED_BOOKED
        if not allow_over_capacity and self._places_used(day, slot, exclude) >= CAPACITY_PER_SLOT:
            return SlotStatus.PERIOD_FULL
        return SlotStatus.AVAILABLE

    async def slot_status(self, product_id: str, day: date, slot: Slot) -> SlotStatus:
        return self._status(product_id, day, slot)

    # ---- holds -------------------------------------------------------------
    async def create_hold(self, request: HoldRequest) -> HoldResult:
        if request.idempotency_key:
            for h in self.holds.values():
                if h.idempotency_key == request.idempotency_key:
                    if h in self._active_holds():
                        return HoldResult("held", h.id, h.expires_at)
                    return HoldResult("idempotency_key_used", h.id)
        status = self._status(request.product_id, request.booking_date, request.slot)
        allowed = status is SlotStatus.AVAILABLE or (
            status is SlotStatus.PERIOD_FULL and request.capacity_override
        )
        if not allowed:
            return HoldResult(status.value)
        hold = _Hold(
            id=uuid4(),
            product_id=request.product_id,
            day=request.booking_date,
            slot=request.slot,
            hold_type=request.hold_type,
            status=HoldStatus.ACTIVE,
            expires_at=self.clock() + timedelta(minutes=request.minutes),
            capacity_override=request.capacity_override,
            idempotency_key=request.idempotency_key,
        )
        self.holds[hold.id] = hold
        return HoldResult("held", hold.id, hold.expires_at)

    async def upgrade_hold(self, hold_id: UUID, hold_type: HoldType, minutes: int) -> HoldResult:
        hold = self.holds.get(hold_id)
        if hold is None or hold not in self._active_holds():
            return HoldResult("not_active", hold_id)
        updated = replace(
            hold, hold_type=hold_type, expires_at=self.clock() + timedelta(minutes=minutes)
        )
        self.holds[hold_id] = updated
        return HoldResult("held", hold_id, updated.expires_at)

    async def release_hold(self, hold_id: UUID, status: HoldStatus) -> HoldStatus:
        if status not in (HoldStatus.RELEASED, HoldStatus.EXPIRED):
            raise ValueError("release status must be 'released' or 'expired'")
        hold = self.holds.get(hold_id)
        if hold is None:
            raise KeyError(hold_id)
        if hold.status is HoldStatus.ACTIVE:
            hold.status = status
        return hold.status

    async def get_hold(self, hold_id: UUID) -> HoldInfo | None:
        hold = self.holds.get(hold_id)
        if hold is None:
            return None
        status = hold.status
        if status is HoldStatus.ACTIVE and hold.expires_at <= self.clock():
            status = HoldStatus.EXPIRED  # same as get_booking_hold()
        return HoldInfo(hold.id, status, hold.expires_at, hold.converted_booking_id)

    # ---- test helpers (simulate the order webhook) -------------------------
    def convert_hold(self, hold_id: UUID) -> UUID:
        hold = self.holds[hold_id]
        hold.status = HoldStatus.CONVERTED
        hold.converted_booking_id = uuid4()
        self.bookings.append(FakeBooking(hold.product_id, hold.day, hold.slot))
        return hold.converted_booking_id
