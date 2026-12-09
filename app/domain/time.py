"""Kuwait time helpers. The 24h rule itself lives in SQL (slot_status); these mirror it for the fake."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.enums import Slot

KUWAIT_TZ = ZoneInfo("Asia/Kuwait")

# Slot start used by the 24h rule (06:30 / 14:30 Asia/Kuwait), as in enforce_booking_integrity.
SLOT_START: dict[Slot, time] = {Slot.MORNING: time(6, 30), Slot.EVENING: time(14, 30)}


def now_kuwait() -> datetime:
    return datetime.now(KUWAIT_TZ)


def slot_start(day: date, slot: Slot) -> datetime:
    return datetime.combine(day, SLOT_START[slot], tzinfo=KUWAIT_TZ)


def is_under_24h(day: date, slot: Slot, now: datetime) -> bool:
    return slot_start(day, slot) < now + timedelta(hours=24)
