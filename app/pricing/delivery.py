"""get_delivery_fee (spec §4.4). Fees come only from public.delivery_zones.

found     → {governorate, area, fee}
ambiguous → several areas match (e.g. "صباح الأحمد" without a number): ask which one
unknown   → farm / chalet / camp / desert / unlisted: never guess, escalate unknown_area
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from app.pricing.area_alias_data import AREA_ALIASES
from app.pricing.normalise import normalise_area
from app.repositories.booking import DeliveryZone

# Checked on the normalised text (ال dropped, ة→ه).
_NON_RESIDENTIAL = re.compile(
    r"(?<!\S)(?:مزرعه|مزارع|شاليه|شاليهات|مخيم|مخيمات|بر|جاخور|استراحه|farm|farms|chalet|chalets|camp|camping|desert)(?!\S)"
)


@dataclass(frozen=True)
class DeliveryResult:
    status: str  # found | ambiguous | unknown
    zone_id: str | None = None
    governorate: str | None = None
    area: str | None = None
    fee: Decimal | None = None
    candidates: list[str] = field(default_factory=list)
    reason: str | None = None  # non_residential | not_found | empty

    @property
    def escalate_reason(self) -> str | None:
        return "unknown_area" if self.status == "unknown" else None

    def to_tool_output(self) -> dict:
        if self.status == "found":
            return {
                "status": "found",
                "governorate": self.governorate,
                "area": self.area,
                "fee": _num(self.fee),
            }
        if self.status == "ambiguous":
            return {"status": "ambiguous", "ask_which": self.candidates}
        return {"status": "unknown", "reason": self.reason, "escalate": "unknown_area"}


def _num(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value.normalize(), "f")
    return text


class DeliveryMatcher:
    def __init__(
        self, zones: list[DeliveryZone], db_aliases: dict[str, UUID] | None = None
    ) -> None:
        self.zones = {z.id: z for z in zones}
        self.index: dict[str, set[str]] = {}
        by_name = {z.area_name: z for z in zones}
        for z in zones:
            self._add(z.area_name, z.id)
            for alias in AREA_ALIASES.get(z.area_name, []):
                self._add(alias, z.id)
        for alias, zone_id in (db_aliases or {}).items():
            if str(zone_id) in self.zones:
                self._add(alias, str(zone_id))
        self._by_name = by_name

    def _add(self, text: str, zone_id: str) -> None:
        key = normalise_area(text)
        if key:
            self.index.setdefault(key, set()).add(zone_id)

    def collisions(self) -> dict[str, set[str]]:
        """Aliases that point at more than one zone with different names (should be empty)."""
        return {k: v for k, v in self.index.items() if len(v) > 1}

    def _result(self, zone_ids: set[str]) -> DeliveryResult:
        if len(zone_ids) == 1:
            z = self.zones[next(iter(zone_ids))]
            return DeliveryResult("found", z.id, z.governorate, z.area_name, Decimal(z.price))
        names = sorted(self.zones[i].area_name for i in zone_ids)
        return DeliveryResult("ambiguous", candidates=names)

    def match(self, area_text: str) -> DeliveryResult:
        text = normalise_area(area_text or "")
        if not text:
            return DeliveryResult("unknown", reason="empty")
        if _NON_RESIDENTIAL.search(text):
            return DeliveryResult("unknown", reason="non_residential")

        if text in self.index:
            return self._result(self.index[text])

        # Longest known name contained in the text as whole words ("السالمية قطعة 5").
        padded = f" {text} "
        contained = [k for k in self.index if f" {k} " in padded]
        if contained:
            longest = max(len(k) for k in contained)
            ids = set().union(*(self.index[k] for k in contained if len(k) == longest))
            return self._result(ids)

        # The text is the start of several names ("صباح الأحمد" → 1..6).
        prefixed = [k for k in self.index if k.startswith(text + " ")]
        if prefixed:
            return self._result(set().union(*(self.index[k] for k in prefixed)))

        return DeliveryResult("unknown", reason="not_found")
