"""check_availability (spec §4.1): the only way the bot learns whether a slot is free."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.catalog import Catalog
from app.domain.enums import Slot, SlotStatus
from app.repositories.booking import BookingRepository

# What the tool may say. 'blocked' is reported as 'unavailable' (never mention the admin);
# linked_booked is reported as package_booked; not_bookable/auto_bookable=false → needs_owner.
_PUBLIC_STATUS: dict[SlotStatus, str] = {
    SlotStatus.AVAILABLE: "available",
    SlotStatus.UNDER_24H: "under_24h",
    SlotStatus.BLOCKED: "unavailable",
    SlotStatus.PACKAGE_BOOKED: "package_booked",
    SlotStatus.LINKED_BOOKED: "package_booked",
    SlotStatus.PERIOD_FULL: "period_full",
    SlotStatus.PAST: "past",
    SlotStatus.NOT_BOOKABLE: "needs_owner",
}


@dataclass(frozen=True)
class AlternativeOption:
    package: str
    slot: Slot


@dataclass(frozen=True)
class AvailabilityAnswer:
    package: str
    date: date
    slot: Slot
    status: str  # available | under_24h | unavailable | package_booked | period_full | past | needs_owner
    raw_status: SlotStatus | None
    same_day_other_packages: list[AlternativeOption] = field(default_factory=list)
    other_slot_free: bool = False

    @property
    def is_available(self) -> bool:
        return self.status == "available"

    def to_tool_output(self) -> dict:
        return {
            "package": self.package,
            "date": self.date.isoformat(),
            "slot": self.slot.value,
            "status": self.status,
            "alternatives": [
                {"package": a.package, "slot": a.slot.value} for a in self.same_day_other_packages
            ],
            "other_slot_free_for_this_package": self.other_slot_free,
        }


class AvailabilityService:
    def __init__(self, repo: BookingRepository, catalog: Catalog) -> None:
        self.repo = repo
        self.catalog = catalog

    async def check(self, package_key: str, day: date, slot: Slot) -> AvailabilityAnswer:
        package = self.catalog.package(package_key)
        if not package.auto_bookable:
            return AvailabilityAnswer(package_key, day, slot, "needs_owner", None)

        candidates = [p.product_id for p in self.catalog.auto_bookable()]
        result = await self.repo.check_availability(package.product_id, day, slot, candidates)

        same_day: list[AlternativeOption] = []
        other_slot_free = False
        for alt in result.alternatives:
            if alt.product_id == package.product_id:
                other_slot_free = alt.slot == slot.other
                continue
            other = self.catalog.by_product_id(alt.product_id)
            if other is not None:
                same_day.append(AlternativeOption(other.key, alt.slot))

        return AvailabilityAnswer(
            package=package_key,
            date=day,
            slot=slot,
            status=_PUBLIC_STATUS[result.status],
            raw_status=result.status,
            same_day_other_packages=same_day,
            other_slot_free=other_slot_free,
        )
