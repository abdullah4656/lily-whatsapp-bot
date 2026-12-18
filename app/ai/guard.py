"""Guard (spec §6): checks every reply before it is sent or drafted.

A failed check makes the orchestrator ask the model once more; a second failure escalates
`technical` and the customer gets the deferral phrase instead.

Checks:
- money:        a KWD amount that no tool returned in this conversation
- availability: "متوفر / available" without a check_availability result this turn that found
                something free (the slot itself or the alternatives it returned)
- forbidden:    [SEND_MEDIA, (مرفق…, Python, bot, AI (and Arabic equivalents)
- confirmation: "confirmed" wording before payment; "booked for you" wording without a hold
- deferral:     the deferral phrase repeated while already waiting for the owner
- length:       over ~700 characters, not counting the bill text
- empty:        no text at all
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.ai.tools import DEFERRAL, money_values

MAX_CHARS = 700
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
_CURRENCY = r"(?:د\.?\s?ك|دك|دينار|دنانير|KWD|KD|K\.D\.?)"
_NUM = r"(\d+(?:[.,]\d+)?)"
_MONEY = [
    re.compile(_NUM + r"\s*" + _CURRENCY, re.IGNORECASE),
    re.compile(_CURRENCY + r"\s*" + _NUM, re.IGNORECASE),
]
_AR = r"\u0621-\u064A\u066E-\u06D3\u06FA-\u06FF"  # Arabic LETTERS only (not ، ؟ ؛ or digits)
# Positive availability claims. "المتوفرة" (the available …, e.g. vendors) is not a claim.
_AVAILABLE = re.compile(
    rf"(?<![{_AR}])(?:متوفر|متوفرة|متوفره|متاح|متاحة|متاحه|فاضي|فاضية|فاضيه)(?![{_AR}])"
    r"|\bavailable\b|\bfree on\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(
    r"(?:مو|مب|موب|غير|ليس|ما|ما\s*هو|ما\s*هي|مهو|مهي|مو\s*هو|not|isn't|is not)\s*$", re.IGNORECASE
)
_FORBIDDEN = re.compile(
    rf"\[SEND_MEDIA|\(\s*مرفق|\bpython\b|\bbots?\b|\bA\.?I\.?\b|\bchat ?gpt\b|"
    rf"(?<![{_AR}])(?:ال)?(?:بوت|روبوت)(?![{_AR}])|ذكاء\s*اصطناعي",
    re.IGNORECASE,
)
# asking for the address or sending the form = collecting booking details
_ASKS_DETAILS = re.compile(r"لاعتماد الطلب|القطعة|الشارع|المنزل|عنوانكم|العنوان\s*[:(؟?]")
# the model talking ABOUT the customer or its own reasoning instead of TO the customer
# (seen once after a screenshot: "الصورة ضيافة الورد، فسألتهم عن الفترة وبس.")
_META = re.compile(
    r"سألتهم|أسألهم|بسألهم|نسألهم|سألته|رديت عليهم|(?<![؀-ۿ])العميل(?:ة)?(?![؀-ۿ])|"
    r"(?i:\bthe customer\b)|(?<![؀-ۿ])الصورة (?:هي |فيها |تبين )?(?:ضيافة|ستاند)"
)
_CONFIRMED = re.compile(
    r"تم\s*(?:تأكيد|تاكيد)|حجزكم\s*(?:مؤكد|مأكد|تأكد)|(?<![؀-ۿ])مؤكد(?![؀-ۿ])"
    r"|\bconfirmed\b|\bbooking is confirmed\b",
    re.IGNORECASE,
)
_BOOKED = re.compile(
    r"تم\s*(?:الحجز|حجز)|حجزنا\s*لكم|ثبتنا|تم\s*(?:تثبيت|التثبيت)|\bbooked (?:it )?for you\b"
    r"|\bwe(?:'ve| have) booked\b",
    re.IGNORECASE,
)


@dataclass
class GuardContext:
    conversation_outputs: list[Any]  # tool outputs of earlier turns
    turn_outputs: list[Any]
    availability: list[dict[str, Any]]  # check_availability outputs this turn
    quote_text: str | None
    held_this_turn: bool
    has_active_hold: bool
    stage: str
    waiting_at_start: bool
    # Client (2026-12-16): booking details only after the customer said yes (the form went out)
    form_sent: bool = True
    has_address: bool = False  # the customer already gave address details themselves


@dataclass
class GuardResult:
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _amounts(text: str) -> set[Decimal]:
    t = text.translate(_DIGITS)
    out: set[Decimal] = set()
    for rx in _MONEY:
        for m in rx.finditer(t):
            out.add(Decimal(m.group(1).replace(",", ".")).normalize())
    return out


# "إذا كان الموعد الجديد متوفر" / "if it is available": a condition, not a claim. Only the clause
# the word sits in counts (a comma or full stop ends it).
_CLAUSE_START = re.compile(r"[.!?؟،,؛;\n]")
_CONDITIONAL = re.compile(r"(?:^|\s)(?:إذا|اذا|إن|لو|في حال|if|in case|whether)\s", re.IGNORECASE)


def _claims_available(text: str) -> bool:
    for m in _AVAILABLE.finditer(text):
        before = text[max(0, m.start() - 10) : m.start()]
        if _NEGATED.search(before):
            continue
        starts = [c.end() for c in _CLAUSE_START.finditer(text, 0, m.start())]
        clause = text[starts[-1] if starts else 0 : m.start()]
        if _CONDITIONAL.search(" " + clause):
            continue
        return True
    return False


def _has_free_option(result: dict[str, Any]) -> bool:
    """The asked slot is free, or the same check returned free alternatives (other packages that
    slot, or the other slot that day) that the reply may offer."""
    return (
        result.get("status") in ("available", "held_for_you")
        or bool(result.get("alternatives"))
        or bool(result.get("other_slot_free_for_this_package"))
    )


def check_reply(text: str, ctx: GuardContext) -> GuardResult:
    r = GuardResult()
    body = (text or "").strip()
    if not body:
        r.problems.append("empty: write a short reply for the customer")
        return r

    known = money_values(ctx.conversation_outputs + ctx.turn_outputs)
    unknown = sorted(a for a in _amounts(body) if a not in known)
    if unknown:
        r.problems.append(
            "money: you wrote "
            + ", ".join(format(a, "f") for a in unknown)
            + " KWD but no tool returned that amount. Only state amounts that a tool returned."
        )

    if _claims_available(body) and not any(_has_free_option(a) for a in ctx.availability):
        r.problems.append(
            "availability: you said something is available without a check_availability result "
            "'available' in this turn. Call check_availability first, or do not claim it."
        )

    if not ctx.form_sent and not ctx.has_address and _ASKS_DETAILS.search(body):
        r.problems.append(
            "too early: the customer has not said yes to booking yet, so do not ask for the "
            "address or booking details. Answer what they asked; after a yes, call "
            "start_booking_form."
        )

    meta = _META.search(body)
    if meta:
        r.problems.append(
            f"meta: remove '{meta.group(0)}'. Write only the message to the customer, speaking to "
            "them directly (تقدرون، حابين); never describe the picture, the customer or your "
            "reasoning."
        )

    m = _FORBIDDEN.search(body)
    if m:
        r.problems.append(
            f"forbidden: remove '{m.group(0)}'. Images go only through send_media; never mention "
            "bots, AI or code."
        )

    if _CONFIRMED.search(body) and ctx.stage != "confirmed":
        r.problems.append(
            "confirmation: the booking is not confirmed until payment. Do not say it is confirmed."
        )
    elif _BOOKED.search(body) and not (ctx.held_this_turn or ctx.has_active_hold):
        r.problems.append("confirmation: nothing is held or booked yet. Do not say it is booked.")

    if ctx.waiting_at_start and any(p in body for p in DEFERRAL.values()):
        r.problems.append(
            "deferral: you already told the customer you are checking with the team; do not "
            "repeat it. Answer only the general question, or acknowledge briefly."
        )

    length = len(body.replace(ctx.quote_text, "")) if ctx.quote_text else len(body)
    if length > MAX_CHARS:
        r.problems.append(f"length: {length} characters; keep it under {MAX_CHARS}.")
    return r
