"""check_requested_time (spec §4.3, §7 Timing).

inside_window  → save preferred_time; reply with the 'driver will prioritise' phrase. Never refuse.
outside_window → never refuse or argue; collect details; escalate outside_window_time.
unclear        → ask the customer for a time (the tool gives the window to quote).

Windows come from settings (morning 06:30–08:30, evening 14:30–18:30, inclusive).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import time
from typing import Any

from app.domain.enums import Slot

# Wording follows spec §7; [TODO-CLIENT: approve exact wording]
PHRASES = {
    "inside": {
        "ar": "أبشروا، سجلنا الوقت اللي تفضلونه 🙏 وبنبلغ السايق يعطي وقتكم الأولوية قدر الإمكان "
        "حسب خط السير والمناطق، ضمن فترة التوصيل الأساسية.",
        "en": "Noted 🙏 We will inform the driver to prioritise your preferred time as much as possible "
        "depending on the delivery route and areas, within our standard delivery window.",
    },
    "outside": {
        "ar": "حاضر، دقايق أتأكد لكم من توفر الستاند مع الإدارة وأردلكم خبر 💜",
        "en": "Give me just a moment to double-check this with our team and get right back to you 🙏",
    },
}

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_FULL_DAY = re.compile(
    r"طول اليوم|كل اليوم|اليوم كامل|اليوم كله|يوم كامل|الفترتين|full day|all day|whole day|both slots|"
    r"من الصبح (?:لين|الى|إلى|لـ?) ?(?:الليل|المسا|العصر)"
)
_AM = re.compile(r"\b(?:am|a\.m\.?)\b|الصبح|صباح|الصباح|صباحا|صباحاً|الفجر|فجر|(?<!\S)ص(?!\S)")
_PM = re.compile(
    r"\b(?:pm|p\.m\.?)\b|مساء|مساءً|المسا|المساء|مسا|العصر|عصر|الظهر|ظهر|الظهرية|بالليل|الليل|ليل|(?<!\S)م(?!\S)"
)
_NOON = re.compile(r"الظهر|ظهر|noon|midday")
_WORD_NUMBERS = {
    "وحدة": 1,
    "واحد": 1,
    "ثنتين": 2,
    "اثنين": 2,
    "ثلاث": 3,
    "ثلاثة": 3,
    "اربع": 4,
    "أربع": 4,
    "خمس": 5,
    "ست": 6,
    "سبع": 7,
    "ثمان": 8,
    "ثمن": 8,
    "تسع": 9,
    "عشر": 10,
    "احدعش": 11,
    "حدعش": 11,
    "اثنعش": 12,
    "ثنعش": 12,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_WORD_RE = "|".join(sorted(_WORD_NUMBERS, key=len, reverse=True))
_TIME = re.compile(
    rf"(?P<h>(?<!\d)\d{{1,2}}(?!\d)|(?<!\w)(?:{_WORD_RE})(?!\w))(?:\s*[:.]\s*(?P<m>\d{{2}}))?"
    r"(?P<frac>\s*(?:و\s*نص|ونص|و\s*ربع|وربع|الا\s*ربع|إلا\s*ربع|and a half|thirty|half))?"
)
_RANGE_SEP = re.compile(r"\s*(?:-|–|الى|إلى|لين|لـ|to|until|till|و|and)\s*")


@dataclass(frozen=True)
class Window:
    start: time
    end: time
    ends_at: time

    @classmethod
    def from_setting(cls, value: dict[str, str]) -> Window:
        return cls(*(time.fromisoformat(value[k]) for k in ("start", "end", "ends_at")))

    def contains(self, t: time) -> bool:
        return self.start <= t <= self.end


@dataclass(frozen=True)
class TimingResult:
    status: str  # inside_window | outside_window | unclear
    slot: Slot
    window: Window
    requested: tuple[time, ...] = ()
    escalate_reason: str | None = None

    def to_tool_output(self, language: str = "ar") -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "slot": self.slot.value,
            "window": {
                "delivery_from": self.window.start.strftime("%H:%M"),
                "delivery_to": self.window.end.strftime("%H:%M"),
                "stays_until": self.window.ends_at.strftime("%H:%M"),
            },
            "requested": [t.strftime("%H:%M") for t in self.requested],
        }
        if self.status == "inside_window":
            out["preferred_time"] = "-".join(t.strftime("%H:%M") for t in self.requested)
            out["approved_phrase"] = PHRASES["inside"][language]
        elif self.status == "outside_window":
            out["approved_phrase"] = PHRASES["outside"][language]
            out["escalate"] = self.escalate_reason
        return out


def windows_from_settings(settings: dict[str, Any]) -> dict[Slot, Window]:
    return {
        Slot.MORNING: Window.from_setting(settings["morning_window"]),
        Slot.EVENING: Window.from_setting(settings["evening_window"]),
    }


def _normalise(text: str) -> str:
    t = text.translate(_ARABIC_DIGITS).lower()
    t = re.sub(r"[ـً-ْ]", "", t)  # tatweel + diacritics
    t = t.replace("الساعه", " ").replace("الساعة", " ").replace("ساعه", " ").replace("ساعة", " ")
    return re.sub(r"\s+", " ", t).strip()


def _to_time(m: re.Match[str], slot: Slot, am: bool, pm: bool, noon: bool) -> time | None:
    raw_h = m.group("h")
    hour = int(raw_h) if raw_h.isdigit() else _WORD_NUMBERS[raw_h]
    minute = int(m.group("m")) if m.group("m") else 0
    frac = (m.group("frac") or "").replace(" ", "")
    if frac in ("ونص", "andahalf", "thirty", "half"):
        minute = 30
    elif frac == "وربع":
        minute = 15
    elif frac in ("الاربع", "إلاربع"):
        hour, minute = hour - 1, 45
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    if hour <= 12:
        if pm and not (noon and hour == 12):
            hour = hour + 12 if hour < 12 else 12
        elif am:
            hour = 0 if hour == 12 else hour
        elif slot is Slot.EVENING:
            hour = hour + 12 if hour < 12 else 12
        elif hour < 5:  # morning slot, "2" without am/pm is not 2 AM
            hour += 12
    return time(hour % 24, minute)


def parse_times(text: str, slot: Slot) -> tuple[time, ...] | str:
    """Returns the requested time(s), 'full_day', or 'unclear'."""
    t = _normalise(text)
    if _FULL_DAY.search(t):
        return "full_day"
    am, pm, noon = bool(_AM.search(t)), bool(_PM.search(t)), bool(_NOON.search(t))
    matches = [m for m in _TIME.finditer(t) if m.group("h")]
    times = [x for m in matches[:2] if (x := _to_time(m, slot, am, pm, noon)) is not None]
    if len(matches) >= 2 and len(times) == 2:
        between = t[matches[0].end() : matches[1].start()]
        if _RANGE_SEP.fullmatch(between) or between.strip() in ("", "-", "–"):
            return tuple(times)
    if times:
        return (times[0],)
    if noon:
        return (time(12, 0),)
    return "unclear"


def check_requested_time(
    slot: Slot, requested_text: str, windows: dict[Slot, Window]
) -> TimingResult:
    window = windows[slot]
    parsed = parse_times(requested_text, slot)
    if parsed == "full_day":
        return TimingResult("outside_window", slot, window, (), "outside_window_time")
    if parsed == "unclear":
        return TimingResult("unclear", slot, window)
    if all(window.contains(t) for t in parsed):
        return TimingResult("inside_window", slot, window, parsed)
    return TimingResult("outside_window", slot, window, parsed, "outside_window_time")
