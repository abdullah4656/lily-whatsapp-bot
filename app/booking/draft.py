"""save_booking_details (spec §4.5, §5): validate fields into the booking draft.

Returns what was saved, what was rejected (with a reason), what is still missing, and an
escalation reason when a saved value needs the owner (hostess, stairs, unknown area).
The draft is a plain dict stored in bot.conversations.booking_draft.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.booking.logistics import check_logistics, is_ground_floor
from app.booking.trays import TrayError, tray_addons, validate_tray
from app.catalog import Catalog, Package
from app.domain.enums import FloorRule, Slot
from app.domain.time import now_kuwait
from app.pricing.delivery import DeliveryMatcher
from app.seed.data import GIFT_FIELDS

PACKAGE_SPECIFIC = {
    "drinks",
    "phrases",
    "circle_phrase",
    "phrase",
    "frame_phrase_or_image",
    "cakes",
    "trays",
    "drink_swap",
    "flavour_split",
}
DRINK_SWAPS = {"1_coffee_1_tea", "2_coffee", "2_tea"}
FLAVOUR_SPLITS = {"2_vanilla_1_chocolate", "1_vanilla_2_chocolate"}
TRAY_ADDON_KEYS = {
    "tray_chocolate",
    "tray_sweets",
    "tray_savory",
    "swap_to_chocolate",
    "swap_savory_to_sweets",
}
_KW_PHONE = re.compile(r"^(?:\+?965)?([2569]\d{7})$")


@dataclass
class SaveResult:
    draft: dict[str, Any]
    saved: list[str] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    escalate: list[str] = field(default_factory=list)

    def reject(self, name: str, reason: str) -> None:
        self.rejected.append({"field": name, "reason": reason})

    def to_tool_output(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "saved": self.saved,
            "rejected": self.rejected,
            "missing": self.missing,
        }
        if self.escalate:
            out["escalate"] = sorted(set(self.escalate))
        return out


def normalise_phone(value: str) -> str | None:
    digits = re.sub(r"[\s\-()]", "", str(value)).translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    )
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    m = _KW_PHONE.match(digits)
    if m:
        return "+965" + m.group(1)
    if re.fullmatch(r"\+\d{8,15}", digits):
        return digits
    return None


def _text(value: Any, max_len: int = 120) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    s = str(value).strip()
    return s if s and len(s) <= max_len else None


class DraftService:
    def __init__(
        self,
        catalog: Catalog,
        matcher: DeliveryMatcher,
        clock: Callable[[], datetime] = now_kuwait,
    ) -> None:
        self.catalog = catalog
        self.matcher = matcher
        self.clock = clock

    # ------------------------------------------------------------------ public
    def save(self, draft: dict[str, Any], fields: dict[str, Any]) -> SaveResult:
        result = SaveResult(draft=dict(draft))
        d = result.draft

        # The package first: everything else is checked against it.
        if "package" in fields:
            self._set_package(result, fields["package"])
        package = self._package(d)

        for name, value in fields.items():
            if name == "package":
                continue
            handler = getattr(self, f"_f_{name}", None)
            if handler is None:
                result.reject(name, "unknown_field")
                continue
            if name in PACKAGE_SPECIFIC and package is None:
                result.reject(name, "choose_package_first")
                continue
            if name in PACKAGE_SPECIFIC and name not in package.required_fields:
                result.reject(name, f"not_allowed_for_{package.key}")
                continue
            reason = handler(d, value, package, result)
            if reason:
                result.reject(name, reason)
            else:
                result.saved.append(name)

        self._check_logistics(result, package)
        result.missing = self.missing(d)
        # Gifts: escalate once the gift details are complete, BEFORE any recipient contact (§14.8).
        if d.get("is_gift") and not any(f in result.missing for f in GIFT_FIELDS):
            result.escalate.append("gift_order")
        return result

    def missing(self, d: dict[str, Any]) -> list[str]:
        package = self._package(d)
        if package is None:
            return ["package"]
        required = [f for f in package.required_fields if f not in ("flavour_split", "stairs_wide")]
        # notes may be empty ("no notes") once asked; everything else needs a value.
        missing = [
            f for f in required if f not in d or d[f] is None or (d[f] == "" and f != "notes")
        ]
        ground = is_ground_floor(d.get("floor"))
        if (
            ground is False
            and package.floor_rule is FloorRule.WIDE_STAIRS
            and d.get("stairs_wide") is None
        ):
            missing.append("stairs_wide")
        if "ice_cream_biscuits_20" in {a["key"] for a in d.get("addons") or []} and not d.get(
            "flavour_split"
        ):
            missing.append("flavour_split")
        if d.get("area") and not d.get("delivery"):
            missing.append("area")  # saved text not matched to a zone yet
        if d.get("is_gift"):
            missing += [f for f in GIFT_FIELDS if not d.get(f)]
        return missing

    # ---------------------------------------------------------------- helpers
    def _package(self, d: dict[str, Any]) -> Package | None:
        key = d.get("package")
        return self.catalog.packages.get(key) if key else None

    def _set_package(self, result: SaveResult, key: Any) -> None:
        d = result.draft
        if key not in self.catalog.packages:
            result.reject("package", "unknown_package")
            return
        package = self.catalog.packages[key]
        if d.get("package") not in (None, key):
            for name in list(d):
                if name in PACKAGE_SPECIFIC and name not in package.required_fields:
                    d.pop(name)
            d["addons"] = [
                a for a in d.get("addons") or [] if key in self.catalog.addons[a["key"]].applies_to
            ]
        d["package"] = key
        result.saved.append("package")
        # 1 coffee + 1 tea is what the package includes: never ask, change it only on request
        if "drink_swap" in package.required_fields:
            d.setdefault("drink_swap", "1_coffee_1_tea")
        if not package.auto_bookable:
            result.escalate.append("tawziat_request")

    def _check_logistics(self, result: SaveResult, package: Package | None) -> None:
        d = result.draft
        if package is None or "floor" not in d:
            return
        check = check_logistics(self.catalog, package.key, d.get("floor"), d.get("stairs_wide"))
        if check.status == "ground_only":
            d.pop("floor", None)
            if "floor" in result.saved:
                result.saved.remove("floor")
            result.reject("floor", "ice_cream_ground_floor_only")
        elif check.escalate_reason:
            result.escalate.append(check.escalate_reason)

    # ------------------------------------------------------------- validators
    # Each returns None when saved, or a rejection reason.
    def _f_customer_name(self, d, v, p, r):
        s = _text(v, 80)
        if not s:
            return "invalid_name"
        d["customer_name"] = s

    def _f_phone(self, d, v, p, r):
        phone = normalise_phone(v)
        if not phone:
            return "invalid_phone"
        d["phone"] = phone

    def _f_date(self, d, v, p, r):
        try:
            day = v if isinstance(v, date) else date.fromisoformat(str(v))
        except ValueError:
            return "use_YYYY-MM-DD"
        if day < self.clock().date():
            return "date_in_past"
        d["date"] = day.isoformat()

    def _f_slot(self, d, v, p, r):
        try:
            d["slot"] = Slot(str(v).lower()).value
        except ValueError:
            return "slot_must_be_morning_or_evening"

    def _f_preferred_time(self, d, v, p, r):
        s = _text(v, 40)
        if not s:
            return "invalid_time"
        d["preferred_time"] = s

    def _f_area(self, d, v, p, r):
        s = _text(v, 80)
        if not s:
            return "invalid_area"
        match = self.matcher.match(s)
        if match.status == "found":
            d["area"] = match.area
            d["delivery"] = {
                "zone_id": match.zone_id,
                "governorate": match.governorate,
                "area": match.area,
                "fee": str(match.fee),
            }
            return None
        if match.status == "ambiguous":
            return "ambiguous_area: " + " / ".join(match.candidates)
        d["area"] = s
        d.pop("delivery", None)
        r.escalate.append("unknown_area")
        return None  # saved as text; the owner sets the fee

    def _short(self, key):
        def handler(d, v, p, r):
            s = _text(v, 40)
            if not s:
                return f"invalid_{key}"
            d[key] = s

        return handler

    def _f_block(self, d, v, p, r):
        return self._short("block")(d, v, p, r)

    def _f_street(self, d, v, p, r):
        return self._short("street")(d, v, p, r)

    def _f_house(self, d, v, p, r):
        return self._short("house")(d, v, p, r)

    def _f_floor(self, d, v, p, r):
        if is_ground_floor(v) is None:
            return "say_ground_or_floor_number"
        d["floor"] = v

    def _f_stairs_wide(self, d, v, p, r):
        if not isinstance(v, bool):
            return "must_be_true_or_false"
        d["stairs_wide"] = v

    def _f_notes(self, d, v, p, r):
        d["notes"] = "" if v is None else str(v).strip()[:500]

    def _f_drinks(self, d, v, p, r):
        if not isinstance(v, list) or not 1 <= len(v) <= 4 or not all(_text(x, 40) for x in v):
            return "list_of_up_to_4_drinks"
        d["drinks"] = [str(x).strip() for x in v]

    def _f_phrases(self, d, v, p, r):
        limit = int(p.rules.get("max_phrases", 0))
        if not isinstance(v, list) or not all(_text(x, 60) for x in v):
            return "list_of_phrases"
        if len(v) > limit:
            return f"max_{limit}_phrases"
        d["phrases"] = [str(x).strip() for x in v]

    def _f_circle_phrase(self, d, v, p, r):
        s = _text(v, 60)
        if not s:
            return "invalid_phrase"
        d["circle_phrase"] = s

    def _f_phrase(self, d, v, p, r):
        s = _text(v, 60)
        limit = p.rules.get("phrase_max_words")
        if not s:
            return "invalid_phrase"
        if limit and len(s.split()) > int(limit):
            return f"max_{limit}_words"
        d["phrase"] = s

    def _f_frame_phrase_or_image(self, d, v, p, r):
        s = _text(v, 120)
        if not s:
            return "invalid_value"
        d["frame_phrase_or_image"] = s

    def _f_cakes(self, d, v, p, r):
        options = set(p.rules.get("cake_options", []))
        count = int(p.rules.get("cakes_choose", 2))
        if not isinstance(v, list) or len(v) != count:
            return f"choose_{count}_cakes"
        if not set(v) <= options:
            return "cake_options: " + ", ".join(sorted(options))
        d["cakes"] = list(v)

    def _f_trays(self, d, v, p, r):
        if not isinstance(v, list) or not all(isinstance(t, dict) for t in v):
            return "list_of_trays"
        for t in v:
            reason = validate_tray(p, t)
            if reason:
                return reason
        try:
            tray_addons(p, v)
        except TrayError as exc:
            return str(exc)
        d["trays"] = v

    def _f_drink_swap(self, d, v, p, r):
        if v not in DRINK_SWAPS:
            return "options: " + ", ".join(sorted(DRINK_SWAPS))
        d["drink_swap"] = v

    def _f_flavour_split(self, d, v, p, r):
        if p is None or p.key != "ice_cream":
            return "only_for_ice_cream"
        if v not in FLAVOUR_SPLITS:
            return "options: " + ", ".join(sorted(FLAVOUR_SPLITS))
        d["flavour_split"] = v

    def _f_addons(self, d, v, p, r):
        if p is None:
            return "choose_package_first"
        if not isinstance(v, list):
            return "list_of_addons"
        clean = []
        for item in v:
            key = item.get("key") if isinstance(item, dict) else None
            addon = self.catalog.addons.get(key)
            if addon is None:
                return f"unknown_addon:{key}"
            if key in TRAY_ADDON_KEYS:
                return f"{key}: set trays instead"
            if p.key not in addon.applies_to:
                return f"{key}: not_available_for_{p.key}"
            qty = item.get("qty", 1)
            if not isinstance(qty, int) or qty < 1 or (addon.max_qty and qty > addon.max_qty):
                return f"{key}: invalid_qty"
            if addon.escalate:
                r.escalate.append("hostess_request" if key == "hostess" else "other_policy")
            clean.append({"key": key, "qty": qty})
        keys = [a["key"] for a in clean]
        if (
            len([k for k in keys if k.startswith("cups_")]) > 1
            or len([k for k in keys if k.startswith("cake_plates_")]) > 1
        ):
            return "choose_one_size_of_extra"
        d["addons"] = clean

    def _f_is_gift(self, d, v, p, r):
        if not isinstance(v, bool):
            return "must_be_true_or_false"
        d["is_gift"] = v

    def _f_sender_name(self, d, v, p, r):
        return self._short("sender_name")(d, v, p, r)

    def _f_recipient_name(self, d, v, p, r):
        return self._short("recipient_name")(d, v, p, r)

    def _f_recipient_phone(self, d, v, p, r):
        phone = normalise_phone(v)
        if not phone:
            return "invalid_phone"
        d["recipient_phone"] = phone

    def _f_gift_case(self, d, v, p, r):
        if v not in (1, 2, 3):
            return "gift_case_1_2_or_3"
        d["gift_case"] = v
