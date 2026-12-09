"""BookingRepository: the bot's only door to bookings, availability and holds (spec §14.4).

The real implementation calls the SECURITY DEFINER SQL functions in Supabase
(slot_status, create_booking_hold, upgrade_booking_hold, release_booking_hold,
get_booking_hold) and reads products / delivery_zones / blocked_slots.
The bot never touches public.bookings or public.booking_rejections.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from app.domain.enums import HoldStatus, HoldType, Slot, SlotStatus


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    shopify_product_id: str | None
    linked_product_id: str | None
    is_bookable: bool
    is_active: bool


@dataclass(frozen=True)
class DeliveryZone:
    id: str
    governorate: str
    area_name: str
    price: Decimal


@dataclass(frozen=True)
class Alternative:
    product_id: str
    slot: Slot


@dataclass(frozen=True)
class AvailabilityResult:
    status: SlotStatus
    alternatives: list[Alternative] = field(default_factory=list)


@dataclass(frozen=True)
class HoldRequest:
    product_id: str
    booking_date: date
    slot: Slot
    hold_type: HoldType
    minutes: int
    conversation_id: UUID
    phone: str
    capacity_override: bool = False
    idempotency_key: str | None = None


@dataclass(frozen=True)
class HoldResult:
    """status is 'held' on success, otherwise the slot_status that prevented the hold."""

    status: str
    hold_id: UUID | None = None
    expires_at: datetime | None = None

    @property
    def held(self) -> bool:
        return self.status == "held"


@dataclass(frozen=True)
class HoldInfo:
    hold_id: UUID
    status: HoldStatus
    expires_at: datetime
    converted_booking_id: UUID | None = None


class BookingRepository(ABC):
    @abstractmethod
    async def get_products(self) -> list[Product]: ...

    @abstractmethod
    async def get_delivery_zones(self) -> list[DeliveryZone]: ...

    @abstractmethod
    async def slot_status(self, product_id: str, day: date, slot: Slot) -> SlotStatus: ...

    async def check_availability(
        self,
        product_id: str,
        day: date,
        slot: Slot,
        alternative_product_ids: list[str] | None = None,
    ) -> AvailabilityResult:
        """Status for the request plus alternatives: other candidate packages in the same slot,
        and the other slot of the same day for this package."""
        status = await self.slot_status(product_id, day, slot)
        alternatives: list[Alternative] = []
        for other in alternative_product_ids or []:
            if other == product_id:
                continue
            if await self.slot_status(other, day, slot) is SlotStatus.AVAILABLE:
                alternatives.append(Alternative(other, slot))
        if await self.slot_status(product_id, day, slot.other) is SlotStatus.AVAILABLE:
            alternatives.append(Alternative(product_id, slot.other))
        return AvailabilityResult(status, alternatives)

    @abstractmethod
    async def create_hold(self, request: HoldRequest) -> HoldResult: ...

    @abstractmethod
    async def upgrade_hold(self, hold_id: UUID, hold_type: HoldType, minutes: int) -> HoldResult:
        """Change an active hold's type and expiry in one transaction ('not_active' otherwise)."""

    @abstractmethod
    async def release_hold(self, hold_id: UUID, status: HoldStatus) -> HoldStatus: ...

    @abstractmethod
    async def get_hold(self, hold_id: UUID) -> HoldInfo | None: ...
