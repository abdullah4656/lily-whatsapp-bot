"""check_logistics (spec §4.4).

Ice cream: ground floor only (machine weight/size), even with a lift.
Other packages: upper floors / basements only if the staircase is wide enough.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.catalog import Catalog
from app.domain.enums import FloorRule

_GROUND = re.compile(
    r"^(?:0|g|gf|ground|ground floor|أرضي|ارضي|الأرضي|الارضي|دور أرضي|دور ارضي|الدور الأرضي|الدور الارضي)$"
)
_BASEMENT = re.compile(r"سرداب|قبو|basement|-\s*\d")


@dataclass(frozen=True)
class LogisticsResult:
    status: str  # ok | ground_only | needs_owner | ask_stairs | ask_floor
    escalate_reason: str | None = None

    def to_tool_output(self) -> dict:
        out = {"status": self.status}
        if self.escalate_reason:
            out["escalate"] = self.escalate_reason
        return out


def is_ground_floor(floor: str | int | None) -> bool | None:
    """True / False, or None when unknown."""
    if floor is None:
        return None
    if isinstance(floor, int):
        return floor == 0
    f = re.sub(r"\s+", " ", str(floor).strip().lower())
    if not f:
        return None
    if _GROUND.match(f):
        return True
    if _BASEMENT.search(f) or re.search(r"\d", f) or re.search(r"دور|طابق|floor|level|سطح|roof", f):
        return False
    return None


def check_logistics(
    catalog: Catalog, package_key: str, floor: str | int | None, stairs_wide: bool | None
) -> LogisticsResult:
    package = catalog.package(package_key)
    ground = is_ground_floor(floor)
    if ground is None:
        return LogisticsResult("ask_floor")
    if ground:
        return LogisticsResult("ok")
    if package.floor_rule is FloorRule.GROUND_ONLY:
        return LogisticsResult("ground_only")
    if stairs_wide is None:
        return LogisticsResult("ask_stairs")
    if stairs_wide:
        return LogisticsResult("ok")
    return LogisticsResult("needs_owner", "stairs_check")
