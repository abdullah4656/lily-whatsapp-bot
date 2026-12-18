"""Tools for Claude (spec §5, §14.7, §14.8).

The model never decides or calculates: every status, price, total and approved phrase comes from
these tools, which call the Phase 2 services. Every call is logged in bot.tool_logs.

While a conversation waits for the owner (mode waiting_owner), check_availability, hold_slot,
build_quote and submit_for_payment answer "not_available_while_waiting_for_owner". The tool list
itself never changes (a stable list keeps the prompt cache warm).
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.booking.availability import AvailabilityService
from app.booking.draft import DraftService
from app.booking.holds import HoldService
from app.booking.logistics import check_logistics
from app.booking.timing import check_requested_time, windows_from_settings
from app.catalog import Catalog
from app.domain.enums import ConversationMode, EscalationReason, HoldType, Slot
from app.domain.time import now_kuwait
from app.logging import log
from app.media.library import MediaLibrary
from app.owner.rules import ActiveRules, RuleStore
from app.pricing.catalog import PriceBook
from app.pricing.delivery import DeliveryMatcher
from app.pricing.quote import build_quote, fmt
from app.repositories.booking import BookingRepository
from app.repositories.bot_holds import BotHoldStore
from app.repositories.conversations import Conversation, ConversationStore
from app.repositories.tool_logs import ToolLog, ToolLogStore
from app.seed.data import MEDIA

WAITING_DISABLED = {"check_availability", "hold_slot", "build_quote", "submit_for_payment"}
SYSTEM_ONLY_REASONS = {
    EscalationReason.BOOKING_READY_FOR_PAYMENT,
    EscalationReason.PAYMENT_PROOF_RECEIVED,
}
MEDIA_IDS = [m["id"] for m in MEDIA]

# Deferral phrases (spec §7). Said once, right after escalating.
# Client (2026-12-16): one short phrase for every escalation.
DEFERRAL = {
    "general": "دقايق أتأكد لكم من المسؤولة وأرد لكم خبر 💜",
    "stand": "دقايق أتأكد لكم من المسؤولة وأرد لكم خبر 💜",
    "en": "Give me just a moment to double-check this with our team and get right back to you 🙏",
}
_STAND_REASONS = {EscalationReason.OUTSIDE_WINDOW_TIME, EscalationReason.PERIOD_FULL}
# Questions about the requested date/slot/time: they no longer apply when the customer changes it.
WITHDRAWABLE = {
    EscalationReason.UNDER_24H.value,
    EscalationReason.PERIOD_FULL.value,
    EscalationReason.OUTSIDE_WINDOW_TIME.value,
}

# [TODO-CLIENT: approve wording]
PAYMENT_SAY = {
    ("link", "ar"): "أبشروا 💜 الموعد محجوز لكم مؤقتاً ساعتين، وبيوصلكم رابط الدفع خلال دقايق.",
    ("link", "en"): "Done 💜 The slot is held for you for 2 hours, and the payment link will reach "
    "you in a few minutes.",
    (
        "deema",
        "ar",
    ): "أبشروا 💜 الموعد محجوز لكم مؤقتاً ساعتين، وبيوصلكم رابط الدفع عن طريق ديمه خلال دقايق.",
    ("deema", "en"): "Done 💜 The slot is held for you for 2 hours, and the Deema payment link "
    "will reach you in a few minutes.",
}

WEEKDAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Fixed messages from the client (2026-12-15/16), built by code so their wording never drifts.
PERIOD_AR = {"morning": ("الصباحية", "صباحي"), "evening": ("المسائية", "مسائي")}
SLOT_EN = {"morning": "morning", "evening": "evening"}
BOOKED_SAY = {"ar": "نعتذر منكم، هالباكج بهالفترة محجوز والله 💜",
              "en": "Sorry, this package is already booked for that period 💜"}  # fmt: skip
FORM_LINES = {  # the package's own lines of the booking form
    "stand_naseem": [],
    "ice_cream": [],
    "stand_dafwa": ["العبارات المطلوبة (5 كحد أقصى):"],
    "lily_cake": ["نوعين الكيك:", "العبارات المطلوبة (5 كحد أقصى):", "عبارة الدائرة:"],
    "diyafa_mawj": ["محلات الصواني (شوكولاتة، حلو عربي، موالح):", "العبارة (4 كلمات كحد أقصى):"],
    "diyafa_rose": ["محلات الصواني (شوكولاتة، موالح):", "عبارة أو صورة الإطار:"],
}


def available_say(name: str, day: date, slot: str, language: str) -> str:
    if language == "en":
        return (f"{name} on {WEEKDAYS_EN[day.weekday()]} {day.day}/{day.month}\n"
                f"The {SLOT_EN[slot]} period is available ✅\nWould you like to book?")  # fmt: skip
    return (f"{name} يوم {WEEKDAYS_AR[day.weekday()]} {day.day}/{day.month}\n"
            f"الفترة {PERIOD_AR[slot][0]} متوفر ✅\nحابين تحجزون؟")  # fmt: skip


def booking_form(package: str, day: date, slot: str) -> str:
    lines = ["لاعتماد الطلب يرجى تعبئة البيانات التالية:", "",
             f"اليوم/التاريخ: {WEEKDAYS_AR[day.weekday()]} {day.day}/{day.month}",
             f"الوقت: {PERIOD_AR[slot][1]}", "الساعة:",
             "العنوان (المنطقة، القطعة، الشارع، المنزل، الدور):",
             *FORM_LINES.get(package, [])]  # fmt: skip
    return "\n".join(lines)


SLOT_AR = {Slot.MORNING: "صباحاً", Slot.EVENING: "مساءً"}


def deferral_phrase(reason: EscalationReason, language: str) -> str:
    if language == "en":
        return DEFERRAL["en"]
    return DEFERRAL["stand"] if reason in _STAND_REASONS else DEFERRAL["general"]


# --------------------------------------------------------------------------- definitions
def _obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


_PACKAGE = {
    "type": "string",
    "description": "Package key: stand_naseem, stand_dafwa, lily_cake, ice_cream, diyafa_mawj, "
    "diyafa_rose, stand_tawziat",
}
_SLOT = {"type": "string", "enum": ["morning", "evening"]}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_current_datetime",
        "description": "Current date and time in Kuwait, and the dates of the next 14 days with "
        "their weekdays. Use it to turn relative dates (tomorrow, next Thursday) into YYYY-MM-DD.",
        "input_schema": _obj({}),
    },
    {
        "name": "get_package_info",
        "description": "Contents, rules, live price, add-ons (with live prices) and the detail "
        "image id of one package. Without a package: the list of packages with their prices.",
        "input_schema": _obj({"package": _PACKAGE}),
    },
    {
        "name": "check_availability",
        "description": "Whether a package can be booked on a date and slot. Returns status "
        "(available, held_for_you, package_booked, period_full, under_24h, unavailable, past, "
        "needs_owner) and "
        "alternatives. Call it before saying a slot is free or taken.",
        "input_schema": _obj(
            {
                "package": _PACKAGE,
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "slot": _SLOT,
            },  # fmt: skip
            ["package", "date", "slot"],
        ),
    },
    {
        "name": "check_requested_time",
        "description": "Checks a delivery time the customer asked for against the slot's delivery "
        "window. Returns inside_window / outside_window / unclear, the window and the approved "
        "phrase. With an empty requested_time it returns the window only.",
        "input_schema": _obj(
            {
                "slot": _SLOT,
                "requested_time": {
                    "type": "string",
                    "description": "The time as the customer said it, e.g. '7:30 الصبح', '11 AM'",
                },
            },
            ["slot", "requested_time"],
        ),  # fmt: skip
    },
    {
        "name": "check_logistics",
        "description": "Whether the package can go to that floor: ok, ground_only (ice cream), "
        "ask_stairs, ask_floor, needs_owner.",
        "input_schema": _obj(
            {
                "package": _PACKAGE,
                "floor": {"type": "string", "description": "'ground', a floor number, 'basement'…"},
                "stairs_wide": {"type": "boolean"},
            },
            ["package", "floor"],
        ),  # fmt: skip
    },
    {
        "name": "get_delivery_fee",
        "description": "Delivery fee for an area as the customer wrote it. found → fee; "
        "ambiguous → ask which of the areas; unknown → never guess, escalate unknown_area.",
        "input_schema": _obj({"area": {"type": "string"}}, ["area"]),
    },
    {
        "name": "save_booking_details",
        "description": "Saves booking details into the draft and returns saved, rejected "
        "(field + reason), missing and sometimes escalate. Fields: package, customer_name, phone, "
        "date (YYYY-MM-DD), slot (morning/evening), preferred_time, area, block, street, house, "
        "floor, stairs_wide (bool), notes ('' = no notes), drinks (list), phrases (list), "
        "circle_phrase, phrase, frame_phrase_or_image, cakes (list of cheesecake/tiramisu/"
        "saffron), trays (full list of {type: chocolate|sweets|savory, supplier, item?, "
        "choices?}), drink_swap (1_coffee_1_tea|2_coffee|2_tea), flavour_split "
        "(2_vanilla_1_chocolate|1_vanilla_2_chocolate), addons (list of {key, qty}), is_gift "
        "(bool), sender_name, recipient_name, recipient_phone, gift_case (1|2|3).",
        "input_schema": _obj(
            {"fields": {"type": "object", "description": "Only the fields to save now."}},
            ["fields"],
        ),
    },
    {
        "name": "build_quote",
        "description": "The exact bill text for the saved draft (live prices + delivery fee). "
        "Send its text unchanged.",
        "input_schema": _obj({}),
    },
    {
        "name": "send_media",
        "description": "Queues an image; it is sent right after your text reply. Ids: "
        + ", ".join(MEDIA_IDS),
        "input_schema": _obj({"media_id": {"type": "string"}}, ["media_id"]),
    },
    {
        "name": "hold_slot",
        "description": "Soft hold (60 minutes) of the package/date/slot saved in the draft, when "
        "the customer wants to think or asks to keep the slot. Blocks it on WhatsApp and the "
        "website.",
        "input_schema": _obj({}),
    },
    {
        "name": "submit_for_payment",
        "description": "After the customer accepted the bill and chose how to pay: holds the slot "
        "for payment (2 hours) and tells the owner. Returns what to tell the customer.",
        "input_schema": _obj(
            {"payment_method": {"type": "string", "enum": ["link", "deema"]}}, ["payment_method"]
        ),
    },
    {
        "name": "escalate_to_owner",
        "description": "Alerts the owner. Blocking reasons put the conversation on hold for the "
        "owner: then say the returned phrase once and promise nothing about that request.",
        "input_schema": _obj(
            {
                "reason": {
                    "type": "string",
                    "enum": [r.value for r in EscalationReason if r not in SYSTEM_ONLY_REASONS],
                },
                "summary": {"type": "string", "description": "Short Arabic summary for the owner"},
                "details": {"type": "string"},
            },
            ["reason", "summary"],
        ),  # fmt: skip
    },
    {
        "name": "start_booking_form",
        "description": "ONLY when the customer said yes to booking (after the availability "
        "message). Needs package, date and slot saved. Returns the booking form: send its 'say' "
        "exactly, nothing else.",
        "input_schema": _obj({}),
    },
    {
        "name": "withdraw_owner_request",
        "description": "While waiting for the owner: the customer changed the request so the "
        "pending question no longer applies (a date that is not within 24 hours, another slot, "
        "a delivery time inside the window). Closes that question and lets you continue "
        "normally; the usual checks then run on the new request.",
        "input_schema": _obj(
            {"what_changed": {"type": "string", "description": "Short Arabic note for the owner"}},
            ["what_changed"],
        ),
    },
]
TOOL_NAMES = [t["name"] for t in TOOLS]


# --------------------------------------------------------------------------------- state
@dataclass
class TurnState:
    """What one turn knows and has done. Persisted fields are written through the store."""

    conversation: Conversation
    turn_id: UUID
    draft: dict[str, Any]
    stage: str
    mode: str
    language: str
    started_mode: str = ""
    queued_media: list[str] = field(default_factory=list)
    escalated: set[str] = field(default_factory=set)  # this turn or already open
    pending_escalations: dict[str, str] = field(default_factory=dict)  # reason → tool
    availability: list[dict[str, Any]] = field(default_factory=list)
    held: bool = False
    quote_text: str | None = None
    outputs: list[Any] = field(default_factory=list)
    rules: ActiveRules = field(default_factory=ActiveRules)  # temporary owner rules in force
    sent_media: set[str] = field(default_factory=set)  # images the customer already received
    customer_texts: list[str] = field(default_factory=list)  # what the customer just wrote
    form_sent: bool = False  # the booking form went out (this turn or before: draft["form_sent"])

    def __post_init__(self) -> None:
        self.started_mode = self.started_mode or self.mode
        self.form_sent = self.form_sent or bool(self.draft.get("form_sent"))


@dataclass
class ToolDeps:
    catalog: Catalog
    prices: PriceBook
    matcher: DeliveryMatcher
    booking: BookingRepository
    holds: BotHoldStore
    conversations: ConversationStore
    media: MediaLibrary
    tool_logs: ToolLogStore
    clock: Callable[[], datetime] = now_kuwait
    # (package, day, slot, asking conversation, period_full) → nudge customers holding that slot
    on_slot_contested: Callable[..., Awaitable[Any]] | None = None
    rules: RuleStore | None = None  # temporary owner rules (app/owner/rules.py)


TEMPORARILY_UNAVAILABLE = (
    "temporarily unavailable: say kindly it is not available at the moment (never why) and offer "
    "another date or package"
)


class ToolInputError(ValueError):
    pass


def _str(inp: dict[str, Any], key: str, required: bool = True) -> str | None:
    v = inp.get(key)
    if v is None or (isinstance(v, str) and not v.strip() and required):
        if required:
            raise ToolInputError(f"{key} is required")
        return None
    if not isinstance(v, str):
        raise ToolInputError(f"{key} must be a string")
    return v.strip()


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ToolInputError("date must be YYYY-MM-DD") from None


def _slot(value: str) -> Slot:
    try:
        return Slot(value.lower())
    except ValueError:
        raise ToolInputError("slot must be morning or evening") from None


def _escalations(output: Any) -> list[str]:
    if not isinstance(output, dict):
        return []
    e = output.get("escalate")
    if isinstance(e, str):
        return [e]
    if isinstance(e, list):
        return [x for x in e if isinstance(x, str)]
    return []


# ------------------------------------------------------------------------------ executor
class ToolExecutor:
    def __init__(self, deps: ToolDeps) -> None:
        self.d = deps

    # services are cheap; built per call so a refreshed catalog is used at once
    def _availability(self) -> AvailabilityService:
        return AvailabilityService(self.d.booking, self.d.catalog)

    def _holds(self) -> HoldService:
        return HoldService(self.d.booking, self.d.holds, self.d.catalog, clock=self.d.clock)

    def _drafts(self) -> DraftService:
        return DraftService(self.d.catalog, self.d.matcher, clock=self.d.clock)

    async def execute(self, state: TurnState, name: str, tool_input: Any) -> tuple[Any, bool]:
        """Returns (output, is_error). Never raises for bad input or a failing service."""
        started = time.perf_counter()
        is_error = False
        inp = tool_input if isinstance(tool_input, dict) else {}
        try:
            if name not in TOOL_NAMES:
                raise ToolInputError(f"unknown tool {name}")
            if name in WAITING_DISABLED and state.mode == ConversationMode.WAITING_OWNER:
                output: Any = {"error": "not_available_while_waiting_for_owner"}
                is_error = True
            else:
                output = await getattr(self, f"_t_{name}")(state, inp)
        except ToolInputError as exc:
            output, is_error = {"error": str(exc)}, True
        except Exception as exc:  # noqa: BLE001 - the model must get an answer, never a crash
            log.exception("tool_failed", tool=name, error=str(exc))
            output, is_error = {"error": "temporary_problem", "escalate": "technical"}, True

        for reason in _escalations(output):
            if reason not in state.escalated:
                state.pending_escalations.setdefault(reason, name)
        state.outputs.append(output)
        await self._log(state, name, tool_input, output, started)
        return output, is_error

    async def _log(self, state: TurnState, name: str, inp: Any, out: Any, started: float) -> None:
        try:
            await self.d.tool_logs.add(
                ToolLog(
                    state.conversation.id,
                    state.turn_id,
                    name,
                    inp,
                    out,
                    int((time.perf_counter() - started) * 1000),
                )  # fmt: skip
            )
        except Exception as exc:  # noqa: BLE001 - logging never breaks a turn
            log.warning("tool_log_failed", tool=name, error=str(exc))

    async def _save_draft(self, state: TurnState, stage: str | None = None) -> None:
        fields: dict[str, Any] = {"booking_draft": state.draft}
        if stage and stage != state.stage:
            state.stage = stage
            fields["stage"] = stage
        await self.d.conversations.set_fields(state.conversation.id, **fields)

    # ---------------------------------------------------------------------------- tools
    async def _t_get_current_datetime(self, state: TurnState, inp: dict) -> dict:
        now = self.d.clock()
        days = [now.date() + timedelta(days=i) for i in range(15)]
        return {
            "date": now.date().isoformat(),
            "weekday_en": WEEKDAYS_EN[now.weekday()],
            "weekday_ar": WEEKDAYS_AR[now.weekday()],
            "time": now.strftime("%H:%M"),
            "timezone": "Asia/Kuwait",
            "next_days": [
                {
                    "date": d.isoformat(),
                    "weekday_en": WEEKDAYS_EN[d.weekday()],
                    "weekday_ar": WEEKDAYS_AR[d.weekday()],
                }  # fmt: skip
                for d in days[1:]
            ],
        }

    async def _price(self, key: str) -> str | None:
        value = await self.d.prices.price(key)
        return fmt(value) if value is not None else None

    async def _t_get_package_info(self, state: TurnState, inp: dict) -> dict:
        key = _str(inp, "package", required=False)
        cat = self.d.catalog
        if not key:
            return {
                "packages": [
                    {
                        "package": p.key,
                        "name_ar": p.name_ar,
                        "name_en": p.name_en,
                        "price": await self._price(p.key),
                        **(
                            {"temporarily_unavailable": True}
                            if p.key in state.rules.paused_packages
                            else {}
                        ),
                    }  # fmt: skip
                    for p in cat.packages.values()
                    if p.auto_bookable
                ],
                "note": "Stand Tawziat is not in the list: only if asked by name.",
            }
        if key not in cat.packages:
            raise ToolInputError("unknown package; use one of " + ", ".join(cat.packages))
        p = cat.packages[key]
        addons = []
        for a in cat.addons_for(key):
            price = await self._price(a.key)
            addons.append(
                {
                    "key": a.key,
                    "name_ar": a.name_ar,
                    "name_en": a.name_en,
                    "price": price
                    if price is not None
                    else ("0" if a.key == "swap_savory_to_sweets" else None),
                    "owner_only": a.escalate,
                }  # fmt: skip
            )
        price = await self._price(key)
        out = {
            "package": key,
            "name_ar": p.name_ar,
            "name_en": p.name_en,
            "price": price,
            "rules": p.rules,
            "floor_rule": p.floor_rule.value,
            "bookable_on_whatsapp": p.auto_bookable,
            "detail_media_id": p.detail_media_id,
            "addons": addons,
            "booking_fields": list(p.required_fields),
        }
        if price is None:
            out["price_note"] = "price unknown: do not state a price, check with the owner"
        if key in state.rules.paused_packages:
            out["temporarily_unavailable"] = True
            out["note"] = TEMPORARILY_UNAVAILABLE
        return out

    async def _t_check_availability(self, state: TurnState, inp: dict) -> dict:
        key = _str(inp, "package")
        if key not in self.d.catalog.packages:
            raise ToolInputError("unknown package")
        day, slot = _date(_str(inp, "date")), _slot(_str(inp, "slot"))
        product_id = self.d.catalog.package(key).product_id
        for h in await self.d.holds.active_for_conversation(state.conversation.id):
            if (h.product_id, h.booking_date, h.slot) == (product_id, day, slot):
                out = {"package": key, "date": day.isoformat(), "slot": slot.value,
                       "status": "held_for_you", "hold_type": h.hold_type.value,
                       "expires_at": h.expires_at.isoformat()}  # fmt: skip
                state.availability.append(out)
                return out
        answer = await self._availability().check(key, day, slot)
        out = answer.to_tool_output()
        out["weekday_ar"] = WEEKDAYS_AR[day.weekday()]
        rules = state.rules
        out["alternatives"] = [a for a in out["alternatives"]
                               if a["package"] not in rules.paused_packages]  # fmt: skip
        blocked = rules.blocks(key, day)
        lang = "en" if state.language == "en" else "ar"
        if blocked and answer.status not in ("past", "under_24h"):
            out.update(status="unavailable", note=TEMPORARILY_UNAVAILABLE)
            if blocked != "date_closed":
                out["say"] = BOOKED_SAY[lang]
            if blocked == "date_closed":
                out.update(alternatives=[], other_slot_free_for_this_package=False,
                           note="no package can be booked on this date (either slot): say it kindly "
                                "(never why) and ask which other date suits them")  # fmt: skip
            state.availability.append(out)
            return out
        if answer.status == "under_24h":
            out["escalate"] = EscalationReason.UNDER_24H.value
        elif answer.status == "needs_owner":
            out["escalate"] = (
                EscalationReason.TAWZIAT_REQUEST.value
                if key == "stand_tawziat"
                else EscalationReason.OTHER_POLICY.value
            )
        elif answer.status == "period_full":
            out["escalate_if_customer_insists"] = EscalationReason.PERIOD_FULL.value
        if answer.status == "available":
            name = (
                self.d.catalog.package(key).name_en
                if lang == "en"
                else self.d.catalog.package(key).name_ar
            )
            out["say"] = available_say(name, day, slot.value, lang)
        elif answer.status in ("package_booked", "period_full", "unavailable"):
            out["say"] = BOOKED_SAY[lang]
        if answer.status in ("package_booked", "period_full") and self.d.on_slot_contested:
            try:
                await self.d.on_slot_contested(key, day, slot, state.conversation.id,
                                               period_full=answer.status == "period_full")  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - a nudge never breaks the turn
                log.warning("nudge_failed", error=str(exc))
        state.availability.append(out)
        return out

    async def _t_check_requested_time(self, state: TurnState, inp: dict) -> dict:
        slot = _slot(_str(inp, "slot"))
        requested = _str(inp, "requested_time", required=False) or ""
        windows = windows_from_settings(self.d.catalog.settings)
        result = check_requested_time(slot, requested, windows)
        out = result.to_tool_output(state.language)
        if not requested:
            out["status"] = "window_only"
        if "escalate" in out:
            # Collect date, package, time and area first; then escalate (spec §4.3).
            out["escalate_after_collecting"] = out.pop("escalate")
            out["collect"] = ["date", "package", "preferred_time", "area"]
        return out

    async def _t_check_logistics(self, state: TurnState, inp: dict) -> dict:
        key = _str(inp, "package")
        if key not in self.d.catalog.packages:
            raise ToolInputError("unknown package")
        stairs = inp.get("stairs_wide")
        if stairs is not None and not isinstance(stairs, bool):
            raise ToolInputError("stairs_wide must be true or false")
        return check_logistics(self.d.catalog, key, _str(inp, "floor"), stairs).to_tool_output()

    async def _t_get_delivery_fee(self, state: TurnState, inp: dict) -> dict:
        return self.d.matcher.match(_str(inp, "area")).to_tool_output()

    async def _t_save_booking_details(self, state: TurnState, inp: dict) -> dict:
        fields = inp.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise ToolInputError("fields must be an object with at least one field")
        draft = dict(state.draft)
        draft.setdefault("phone", state.conversation.phone)
        result = self._drafts().save(draft, fields)
        state.draft = result.draft
        stage = "collecting" if state.stage in ("new", "browsing", "quoted") else None
        if state.stage == "quoted" and result.saved:
            state.draft.pop("quote", None)  # anything changed: the old bill is no longer valid
        await self._save_draft(state, stage)
        return result.to_tool_output()

    async def _t_build_quote(self, state: TurnState, inp: dict) -> dict:
        missing = self._drafts().missing(state.draft)
        if missing:
            return {"status": "incomplete", "missing": missing}
        quote = await build_quote(self.d.catalog, self.d.prices, state.draft)
        if quote.status == "ok" and state.rules.deema_paused and quote.deema is not None:
            # owner paused Deema: no instalment line on the bill
            text = "\n".join(x for x in quote.text.split("\n") if not x.startswith("مع ديمه"))
            quote = replace(quote, text=text, deema=None)
        out = quote.to_tool_output()
        if quote.status == "ok":
            state.quote_text = quote.text
            state.draft["quote"] = {"text": quote.text, "total": fmt(quote.total)}
            await self._save_draft(state, "quoted")
        return out

    async def _t_send_media(self, state: TurnState, inp: dict) -> dict:
        media_id = _str(inp, "media_id")
        if media_id not in MEDIA_IDS:
            raise ToolInputError("unknown media_id; use one of " + ", ".join(MEDIA_IDS))
        if media_id == "general_prices" and "general_prices" in state.sent_media:
            # Client (2026-12-16): the price list goes once; afterwards answer prices in words
            return {"status": "already_sent", "note": "the customer already has the price list: "
                    "do not send it again, answer the price directly in words"}  # fmt: skip
        if not await self.d.media.available(media_id):
            return {"status": "unavailable", "note": "this image is not available right now; "
                    "do not mention it"}  # fmt: skip
        if media_id not in state.queued_media:
            state.queued_media.append(media_id)
        return {"status": "queued"}

    def _slot_from_draft(self, state: TurnState) -> tuple[str, date, Slot] | dict:
        d = state.draft
        missing = [f for f in ("package", "date", "slot") if not d.get(f)]
        if missing:
            return {"status": "incomplete", "missing": missing}
        return d["package"], date.fromisoformat(d["date"]), Slot(d["slot"])

    async def _t_hold_slot(self, state: TurnState, inp: dict) -> dict:
        target = self._slot_from_draft(state)
        if isinstance(target, dict):
            return target
        key, day, slot = target
        if state.rules.blocks(key, day):
            return {"status": "unavailable", "note": TEMPORARILY_UNAVAILABLE}
        outcome = await self._holds().hold(
            state.conversation.id, state.draft.get("phone") or state.conversation.phone,
            key, day, slot, HoldType.SOFT, idempotency_key=f"{state.turn_id}:soft",
        )  # fmt: skip
        out = outcome.to_tool_output()
        if outcome.held:
            state.held = True
            out["minutes"] = int(self.d.catalog.setting("soft_hold_minutes"))
            await self.d.conversations.set_fields(
                state.conversation.id, active_hold_id=outcome.hold_id
            )
        elif outcome.status == "under_24h":
            out["escalate"] = EscalationReason.UNDER_24H.value
        return out

    async def _t_submit_for_payment(self, state: TurnState, inp: dict) -> dict:
        method = _str(inp, "payment_method")
        if method not in ("link", "deema"):
            raise ToolInputError("payment_method must be link or deema")
        if method == "deema" and state.rules.deema_paused:
            return {"status": "deema_unavailable",
                    "note": "Deema is not available at the moment: say so kindly (never why) and "
                            "offer the payment link instead; submit again with payment_method link "
                            "once the customer agrees"}  # fmt: skip
        target = self._slot_from_draft(state)
        if isinstance(target, tuple) and state.rules.blocks(target[0], target[1]):
            return {"status": "unavailable", "note": TEMPORARILY_UNAVAILABLE}
        missing = self._drafts().missing(state.draft)
        if missing:
            return {"status": "incomplete", "missing": missing}
        quote = await build_quote(self.d.catalog, self.d.prices, state.draft)
        if quote.status != "ok":
            return quote.to_tool_output()
        if state.draft.get("quote", {}).get("total") != fmt(quote.total):
            # Prices changed since the customer saw the bill: show the new one first.
            state.draft["quote"] = {"text": quote.text, "total": fmt(quote.total)}
            state.quote_text = quote.text
            await self._save_draft(state, "quoted")
            return {"status": "bill_changed", "text": quote.text, "total": fmt(quote.total),
                    "note": "send this bill and ask again before submitting"}  # fmt: skip

        key, day, slot = self._slot_from_draft(state)  # complete: missing is empty
        outcome = await self._holds().hold(
            state.conversation.id, state.draft.get("phone") or state.conversation.phone,
            key, day, slot, HoldType.PAYMENT, idempotency_key=f"{state.turn_id}:payment",
        )  # fmt: skip
        if not outcome.held:
            out = outcome.to_tool_output()
            if outcome.status == "under_24h":
                out["escalate"] = EscalationReason.UNDER_24H.value
            return out

        state.held = True
        state.draft["payment_method"] = method
        await self.d.conversations.set_fields(state.conversation.id, active_hold_id=outcome.hold_id)
        await self._save_draft(state, "awaiting_payment")
        package = self.d.catalog.package(key)
        name = state.draft.get("customer_name") or state.conversation.customer_name or ""
        summary = (
            f"🔔 حجز جاهز – {package.name_ar} – {WEEKDAYS_AR[day.weekday()]} "
            f"{day.day}/{day.month} {SLOT_AR[slot]} – {name} ({state.conversation.phone}) – "
            + ("بانتظار رابط الدفع" if method == "link" else "بانتظار رابط ديمه (4 دفعات)")
        )
        await self.d.conversations.create_alert(
            state.conversation.id,
            EscalationReason.BOOKING_READY_FOR_PAYMENT,
            summary,
            {
                "hold_id": str(outcome.hold_id),
                "expires_at": outcome.expires_at.isoformat(),
                "payment_method": method,
                "bill": quote.text,
                "total": fmt(quote.total),
                "draft": state.draft,
            },  # fmt: skip
        )
        # payment_link_mode bot_sends needs the real payment client (Phase 7): until then the
        # owner sends the link from the AI Inbox.
        return {
            "status": "submitted",
            "hold_minutes": int(self.d.catalog.setting("payment_hold_minutes")),
            "say": PAYMENT_SAY[(method, "en" if state.language == "en" else "ar")],
        }

    async def _t_escalate_to_owner(self, state: TurnState, inp: dict) -> dict:
        try:
            reason = EscalationReason(_str(inp, "reason"))
        except ValueError:
            raise ToolInputError("unknown reason") from None
        if reason in SYSTEM_ONLY_REASONS:
            raise ToolInputError("this reason is raised by the system, not by you")
        return await self.escalate(state, reason, _str(inp, "summary"),
                                   _str(inp, "details", required=False))  # fmt: skip

    async def _t_start_booking_form(self, state: TurnState, inp: dict) -> dict:
        target = self._slot_from_draft(state)
        if isinstance(target, dict):
            return target  # incomplete: package/date/slot missing
        key, day, slot = target
        state.draft["form_sent"] = True
        state.form_sent = True
        await self._save_draft(state, "collecting" if state.stage in ("new", "browsing") else None)
        return {"status": "ok", "say": booking_form(key, day, slot.value),
                "note": "send the 'say' text exactly; then wait for the customer's answers"}  # fmt: skip

    async def _t_withdraw_owner_request(self, state: TurnState, inp: dict) -> dict:
        note = _str(inp, "what_changed")
        alerts = await self.d.conversations.alerts_for(state.conversation.id)
        open_blocking = [a for a in alerts if a.status == "open" and a.blocking]
        closable = [a for a in open_blocking if a.reason in WITHDRAWABLE]
        if not closable:
            return {"status": "nothing_to_withdraw",
                    "note": "this question needs the owner's answer; keep waiting"}  # fmt: skip
        for a in closable:
            await self.d.conversations.update_alert(
                a.id, status="resolved", owner_note=f"العميل غيّر طلبه: {note}",
                resolved_by="bot", resolved_at=self.d.clock(),
            )  # fmt: skip
        still_waiting = [a.reason for a in open_blocking if a not in closable]
        if not still_waiting and state.mode == ConversationMode.WAITING_OWNER:
            state.mode = ConversationMode.BOT.value
            await self.d.conversations.set_fields(state.conversation.id, mode=state.mode)
        return {"status": "withdrawn", "closed": [a.reason for a in closable],
                "still_waiting_on": still_waiting}  # fmt: skip

    async def escalate(
        self, state: TurnState, reason: EscalationReason, summary: str, details: str | None = None
    ) -> dict:
        """Also used by the orchestrator for escalations the model did not raise itself."""
        phrase = deferral_phrase(reason, state.language)
        alerts = await self.d.conversations.alerts_for(state.conversation.id)
        open_same = [a for a in alerts if a.status == "open" and a.reason == reason.value]
        state.escalated.add(reason.value)
        state.pending_escalations.pop(reason.value, None)
        target = _booking_target(state.draft)
        approved = [
            a for a in alerts
            if a.status == "approved" and a.reason == reason.value and target
            and _booking_target((a.payload or {}).get("draft") or {}) == target
        ]  # fmt: skip
        if approved and not open_same:
            # The owner already said yes to exactly this (same package/date/slot): no new alert.
            return {"status": "already_approved", "owner_note": approved[0].owner_note,
                    "note": "the owner already approved this; follow the owner's note"}  # fmt: skip
        if open_same:
            return {"status": "already_with_owner", "alert_id": str(open_same[0].id),
                    "note": "the owner already has this; do not repeat the phrase"}  # fmt: skip
        alert_id = await self.d.conversations.create_alert(
            state.conversation.id, reason, summary,
            {"details": details, "draft": state.draft, "turn_id": str(state.turn_id)},
        )  # fmt: skip
        if reason.is_blocking and state.mode == ConversationMode.BOT:
            state.mode = ConversationMode.WAITING_OWNER.value
            await self.d.conversations.set_fields(state.conversation.id, mode=state.mode)
        return {
            "status": "escalated",
            "alert_id": str(alert_id),
            "blocking": reason.is_blocking,
            "say_once": phrase,
        }


def _booking_target(draft: dict[str, Any]) -> tuple | None:
    keys = ("package", "date", "slot")
    return tuple(draft.get(k) for k in keys) if all(draft.get(k) for k in keys) else None


MONEY_KEYS = {"price", "fee", "total", "deema", "text", "amount"}


def money_values(outputs: list[Any]) -> set[Decimal]:
    """Amounts that tools returned (values under price/fee/total/deema/text keys).

    Used by the guard: a KWD amount in a reply must be one of these.
    """
    found: set[Decimal] = set()

    def add(v: Any) -> None:
        if isinstance(v, bool) or v is None:
            return
        if isinstance(v, (int, float, Decimal)):
            found.add(Decimal(str(v)).normalize())
        elif isinstance(v, str):
            for m in re.findall(r"\d+(?:\.\d+)?", v):
                found.add(Decimal(m).normalize())

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if k in MONEY_KEYS and not isinstance(x, (dict, list)):
                    add(x)
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(outputs)
    return found
