"""Temporary rules from the owner's WhatsApp (OWNER_WHATSAPP_NUMBER writes to the bot's number).

    #help                           this list
    #rules                          active rules, numbered
    #pause bot / #resume bot        all chats wait for the owner
    #pause deema / #resume deema    payment link only
    #pause <package> / #resume <package>     e.g. #pause ice cream, #pause ليلي كيك
    #close 25/12 [27/12]            no bookings on those dates (also 2026-12-25)
    #open 25/12                     cancels the closures that include that date
    #note [2h|30m|1d|until 18:00] text   temporary instruction for the bot
    #cancel 2                       cancels rule number 2 of #rules
Arabic keywords work too: #ايقاف / #تشغيل, #قواعد, #ملاحظة, #الغاء, #اغلاق / #فتح, #مساعدة.
Replies go back to the owner as plain text (the owner just wrote, so the 24h window is open).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from app.domain.time import KUWAIT_TZ
from app.owner.rules import RuleKind
from app.owner.service import OwnerError, OwnerService

BY = "owner (WhatsApp)"

HELP = """أوامر القواعد المؤقتة:
#pause deema / #resume deema – إيقاف ديمه وتشغيلها
#pause bot / #resume bot – إيقاف ردود البوت (كل المحادثات لكم)
#pause ice cream / #resume ice cream – إيقاف باكج (أي اسم باكج)
#close 25/12 27/12 – إغلاق تواريخ · #open 25/12 – فتحها
#note 3h نص التعليمات – تعليمات مؤقتة (بدون مدة: لين تلغونها)
#rules – القواعد الفعالة · #cancel 2 – إلغاء القاعدة رقم 2"""

PAUSE = {"pause", "stop", "ايقاف", "وقف", "اوقف"}
RESUME = {"resume", "start", "تشغيل", "شغل", "رجع"}
WORDS = {
    "help": {"help", "مساعده", "مساعدة"},
    "rules": {"rules", "list", "قواعد", "القواعد"},
    "close": {"close", "اغلاق", "سكر"},
    "open": {"open", "فتح", "افتح"},
    "note": {"note", "ملاحظه", "ملاحظة", "تعليمات"},
    "cancel": {"cancel", "الغاء", "الغ"},
}
BOT_WORDS = {"bot", "البوت", "بوت", "الرد", "الردود"}
DEEMA_WORDS = {"deema", "ديمه", "ديما"}
EXTRA_ALIASES = {
    "ice_cream": ["ice cream", "icecream", "ايس كريم", "الايس كريم"],
    "lily_cake": ["lily cake", "ليلي كيك"],
    "stand_naseem": ["naseem", "نسيم"],
    "stand_dafwa": ["dafwa", "دفوه", "دفوا"],
    "diyafa_mawj": ["mawj", "موج"],
    "diyafa_rose": ["rose", "الورد", "ورد"],
    "stand_tawziat": ["tawziat", "توزيعات"],
}


def norm(text: str) -> str:
    t = text.lower().strip()
    t = re.sub("[إأآ]", "ا", t).replace("ة", "ه").replace("ى", "ي").replace("_", " ")
    return re.sub(r"\s+", " ", t)


def _date(token: str, today: date) -> date | None:
    try:
        return date.fromisoformat(token)
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{4}))?", token)
    if not m:
        return None
    day, month = int(m[1]), int(m[2])
    year = int(m[3]) if m[3] else today.year
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    if not m[3] and d < today:
        d = date(year + 1, month, day)
    return d


def _ends(words: list[str], now: datetime) -> tuple[datetime | None, list[str]]:
    """Optional duration at the start of a #note: 2h, 30m, 1d, until 18:00 / لين 18:00."""
    if not words:
        return None, words
    m = re.fullmatch(r"(\d+)([hmd])", words[0])
    if m:
        unit = {"h": "hours", "m": "minutes", "d": "days"}[m[2]]
        return now + timedelta(**{unit: int(m[1])}), words[1:]
    if words[0] in ("until", "لين", "الى", "إلى") and len(words) > 1:
        t = re.fullmatch(r"(\d{1,2}):(\d{2})", words[1])
        if t:
            local = now.astimezone(KUWAIT_TZ)
            end = local.replace(hour=int(t[1]), minute=int(t[2]), second=0, microsecond=0)
            if end <= local:
                end += timedelta(days=1)
            return end.astimezone(UTC), words[2:]
    return None, words


class OwnerCommands:
    def __init__(self, owner: OwnerService, clock: Callable[[], datetime] | None = None) -> None:
        self.owner = owner
        self.clock = clock or owner.clock

    @staticmethod
    def is_command(text: str | None) -> bool:
        return bool(text) and text.lstrip().startswith("#")

    async def handle(self, text: str) -> str:
        try:
            return await self._handle(text)
        except OwnerError as exc:
            return f"⚠️ {exc.message}"

    async def _package(self, rest: str) -> str | None:
        packages = (await self.owner.rules())["packages"]
        wanted = norm(rest)
        for p in packages:
            aliases = [p["key"], p["name_en"], p["name_ar"], *EXTRA_ALIASES.get(p["key"], [])]
            if any(norm(a) and (norm(a) == wanted or norm(a) in wanted) for a in aliases):
                return p["key"]
        return None

    async def _active(self) -> list[dict]:
        return (await self.owner.rules())["active"]

    async def _handle(self, text: str) -> str:
        words = norm(text.lstrip()[1:]).split()
        if not words:
            return HELP
        cmd, args = words[0], words[1:]
        rest = " ".join(args)
        now = self.clock()
        today = now.astimezone(KUWAIT_TZ).date()

        if cmd in WORDS["help"]:
            return HELP
        if cmd in WORDS["rules"]:
            active = await self._active()
            if not active:
                return "ما في قواعد مؤقتة فعالة الحين ✅"
            return "القواعد الفعالة:\n" + "\n".join(
                f"{i}. {r['label']}"
                + (
                    f" (لين {r['ends_at'].astimezone(KUWAIT_TZ):%d/%m %H:%M})"
                    if r.get("ends_at")
                    else ""
                )
                for i, r in enumerate(active, 1)
            )
        if cmd in PAUSE | RESUME:
            pause = cmd in PAUSE
            if rest in BOT_WORDS:
                kind, value = RuleKind.PAUSE_BOT, {}
            elif rest in DEEMA_WORDS:
                kind, value = RuleKind.PAUSE_DEEMA, {}
            else:
                key = await self._package(rest)
                if key is None:
                    return "⚠️ ما عرفت شنو توقفون. اكتبوا مثلاً: #pause deema أو #pause ice cream"
                kind, value = RuleKind.PAUSE_PACKAGE, {"package": key}
            if pause:
                r = await self.owner.add_rule(kind, value, None, BY)
                return ("✅ هذا مفعل من قبل: " if r.get("already_active") else "⏸️ تم: ") + r[
                    "label"
                ]
            return await self._cancel_matching(lambda r: r["kind"] == kind and r["value"] == value)
        if cmd in WORDS["close"]:
            days = [_date(a, today) for a in args[:2]]
            if not days or None in days:
                return "⚠️ اكتبوا التاريخ مثل: #close 25/12 أو #close 25/12 27/12"
            r = await self.owner.add_rule(RuleKind.CLOSE_DATES,
                                          {"from": days[0].isoformat(), "to": days[-1].isoformat()},
                                          None, BY)  # fmt: skip
            return "⛔ تم: " + r["label"]
        if cmd in WORDS["open"]:
            day = _date(args[0], today) if args else None
            if day is None:
                return "⚠️ اكتبوا التاريخ مثل: #open 25/12"
            return await self._cancel_matching(
                lambda r: (
                    r["kind"] == RuleKind.CLOSE_DATES
                    and r["value"]["from"] <= day.isoformat() <= r["value"]["to"]
                )
            )
        if cmd in WORDS["note"]:
            original = text.lstrip()[1:].split()[1:]  # the owner's own words, not normalised
            ends, body = _ends([w.lower() for w in original], now)
            note = " ".join(original[len(original) - len(body) :])
            if not note.strip():
                return "⚠️ اكتبوا التعليمات بعد #note"
            r = await self.owner.add_rule(RuleKind.NOTE, {"text": note}, ends, BY)
            until = f" لين {ends.astimezone(KUWAIT_TZ):%d/%m %H:%M}" if ends else " (لين تلغونها)"
            return f"📝 تم إضافة التعليمات{until}"
        if cmd in WORDS["cancel"]:
            active = await self._active()
            if not args or not args[0].isdigit() or not 1 <= int(args[0]) <= len(active):
                return "⚠️ اكتبوا رقم القاعدة من #rules، مثلاً: #cancel 1"
            r = active[int(args[0]) - 1]
            await self.owner.cancel_rule(r["id"], BY)
            return "▶️ تم إلغاء: " + r["label"]
        return HELP

    async def _cancel_matching(self, match) -> str:
        hits = [r for r in await self._active() if match(r)]
        if not hits:
            return "ما في قاعدة فعالة بهذا الشكل ✅"
        for r in hits:
            await self.owner.cancel_rule(r["id"], BY)
        return "▶️ رجع طبيعي: " + "، ".join(r["label"] for r in hits)
