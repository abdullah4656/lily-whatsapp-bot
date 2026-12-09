"""Diyafa trays (Mawj / Rose): validation and the add-ons they imply.

A draft holds the FULL tray list, e.g. for Mawj:
  [{"type": "chocolate", "supplier": "nobles"},
   {"type": "sweets", "supplier": "house_28"},
   {"type": "savory", "supplier": "arkan", "item": "grape_leaves"},
   {"type": "chocolate", "supplier": "la_mer", "choices": ["a", "b", "c", "d"]}]

From the package's default trays we derive (never trusting the model to add them up):
- swaps:  savory→sweets free | savory→chocolate +5 | sweets→chocolate +5   (spec §3.3 / original step 6)
- extras: every tray beyond the defaults → tray_chocolate / tray_sweets / tray_savory
Rules: max trays per package, one supplier per tray, supplier must sell that tray type,
no missing (empty) trays, other swaps are not offered.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.catalog import Package

TRAY_TYPES = ("chocolate", "sweets", "savory")
EXTRA_ADDON = {"chocolate": "tray_chocolate", "sweets": "tray_sweets", "savory": "tray_savory"}
# (from default, to chosen) → add-on key, cheapest first
SWAPS: list[tuple[str, str, str]] = [
    ("savory", "sweets", "swap_savory_to_sweets"),
    ("savory", "chocolate", "swap_to_chocolate"),
    ("sweets", "chocolate", "swap_to_chocolate"),
]


class TrayError(ValueError):
    pass


def validate_tray(package: Package, tray: dict[str, Any]) -> str | None:
    """Returns a reason string when the tray is invalid, None when fine."""
    suppliers = package.rules.get("suppliers") or {}
    kind = tray.get("type")
    if kind not in TRAY_TYPES:
        return "unknown_tray_type"
    options = suppliers.get(kind, {})
    supplier = tray.get("supplier")
    if isinstance(supplier, list):
        return "one_supplier_per_tray"
    if supplier not in options:
        return f"supplier_not_available_for_{kind}"
    spec = options[supplier]
    if spec.get("mode") == "choose":
        choices = tray.get("choices")
        if choices is not None and len(choices) != spec["count"]:
            return f"choose_exactly_{spec['count']}"
    if supplier == "arkan" and tray.get("item") not in (None, "savory", "grape_leaves"):
        return "arkan_item_must_be_savory_or_grape_leaves"
    return None


def tray_addons(package: Package, trays: list[dict[str, Any]]) -> list[str]:
    """Add-on keys implied by the tray list. Raises TrayError for anything not allowed."""
    defaults = package.rules.get("default_trays")
    if not defaults:
        if trays:
            raise TrayError("package_has_no_trays")
        return []
    max_trays = int(package.rules.get("max_trays", len(defaults)))
    if len(trays) > max_trays:
        raise TrayError(f"max_{max_trays}_trays")
    for t in trays:
        reason = validate_tray(package, t)
        if reason:
            raise TrayError(reason)

    remaining_defaults = Counter(defaults) - Counter(t["type"] for t in trays)
    remaining_chosen = Counter(t["type"] for t in trays) - Counter(defaults)
    addons: list[str] = []
    for src, dst, key in SWAPS:
        while remaining_defaults[src] and remaining_chosen[dst]:
            remaining_defaults[src] -= 1
            remaining_chosen[dst] -= 1
            addons.append(key)
    left = +remaining_defaults
    if left:
        kind = next(iter(left))
        if any(remaining_chosen.values()):
            raise TrayError(f"swap_from_{kind}_not_offered")
        raise TrayError(f"missing_{kind}_tray")
    for kind, n in (+remaining_chosen).items():
        addons.extend([EXTRA_ADDON[kind]] * n)
    return addons
