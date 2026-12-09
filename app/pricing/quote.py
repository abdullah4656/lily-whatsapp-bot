"""build_quote (spec §4.4): the exact bill text. Numbers come only from Shopify + delivery_zones.

[اسم الباكج] [السعر] دك
توصيل [المنطقة] [سعر التوصيل] دك
[إضافة] [السعر] دك

الإجمالي: [المجموع] دك
مع ديمه الحساب: [قسط ديمه] دك      (only when deema_formula is set)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.booking.trays import TrayError, tray_addons
from app.catalog import Catalog
from app.pricing.catalog import PriceBook


def fmt(value: Decimal) -> str:
    """38 → '38', 38.500 → '38.5', 3.250 → '3.25'."""
    q = value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP).normalize()
    return format(q, "f")


@dataclass(frozen=True)
class QuoteLine:
    label: str
    amount: Decimal


@dataclass(frozen=True)
class QuoteResult:
    status: str  # ok | incomplete | needs_owner
    text: str | None = None
    total: Decimal | None = None
    deema: Decimal | None = None
    lines: list[QuoteLine] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def to_tool_output(self) -> dict[str, Any]:
        if self.status == "ok":
            out: dict[str, Any] = {"status": "ok", "text": self.text, "total": fmt(self.total)}
            if self.deema is not None:
                out["deema"] = fmt(self.deema)
            return out
        out = {"status": self.status, "problems": self.problems}
        if self.status == "needs_owner":
            out["escalate"] = "other_policy"
        return out


def deema_instalment(total: Decimal, formula: Any) -> Decimal | None:
    """deema_formula {"installments": n}: the bill shows total / n (client: Deema = 4 instalments)."""
    if not formula:
        return None
    n = (
        int(formula["installments"])
        if isinstance(formula, dict) and "installments" in formula
        else 0
    )
    if n <= 0:
        raise ValueError(f"unsupported deema_formula: {formula!r}")
    return (total / n).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _addon_counts(draft: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for a in draft.get("addons") or []:
        counts[a["key"]] = counts.get(a["key"], 0) + int(a.get("qty", 1))
    return counts


async def build_quote(catalog: Catalog, prices: PriceBook, draft: dict[str, Any]) -> QuoteResult:
    key = draft.get("package")
    delivery = draft.get("delivery") or {}
    missing = [
        f for f, ok in (("package", key), ("area", delivery.get("fee") is not None)) if not ok
    ]
    if missing:
        return QuoteResult("incomplete", problems=[f"missing:{m}" for m in missing])

    package = catalog.package(key)
    problems: list[str] = []
    if not package.auto_bookable:
        problems.append(f"owner_only_package:{key}")

    counts = _addon_counts(draft)
    if draft.get("trays") is not None:
        try:
            for addon_key in tray_addons(package, draft["trays"]):
                counts[addon_key] = counts.get(addon_key, 0) + 1
        except TrayError as exc:
            problems.append(f"trays:{exc}")

    live = await prices.prices()
    lines: list[QuoteLine] = []
    pkg_price = live.get(key)
    if pkg_price is None:
        problems.append(f"price_unknown:{key}")
    else:
        lines.append(QuoteLine(f"{package.name_ar} {fmt(pkg_price)} دك", pkg_price))

    fee = Decimal(str(delivery["fee"]))
    lines.append(QuoteLine(f"توصيل {delivery['area']} {fmt(fee)} دك", fee))

    for addon_key, qty in counts.items():
        addon = catalog.addons.get(addon_key)
        if addon is None:
            problems.append(f"unknown_addon:{addon_key}")
            continue
        if addon.escalate:
            problems.append(f"owner_addon:{addon_key}")
            continue
        unit = live.get(addon_key)
        if unit is None:
            if addon_key == "swap_savory_to_sweets":
                continue  # free swap: nothing to charge, not printed
            problems.append(f"price_unknown:{addon_key}")
            continue
        if unit == 0:
            continue
        amount = unit * qty
        label = addon.name_ar if qty == 1 else f"{addon.name_ar} ×{qty}"
        lines.append(QuoteLine(f"{label} {fmt(amount)} دك", amount))

    if problems:
        return QuoteResult("needs_owner", problems=problems)

    total = sum((line.amount for line in lines), Decimal(0))
    deema = deema_instalment(total, catalog.settings.get("deema_formula"))
    text = "\n".join(line.label for line in lines) + f"\n\nالإجمالي: {fmt(total)} دك"
    if deema is not None:
        text += f"\nمع ديمه الحساب: {fmt(deema)} دك"
    return QuoteResult("ok", text, total, deema, lines)
