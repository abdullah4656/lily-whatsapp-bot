"""The bot's catalog: packages, add-ons, settings and area aliases from schema bot.

Loaded once and cached by the caller; built from seed data in tests (Catalog.from_seed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import FloorRule
from app.seed.data import ADDONS, CATALOG, SETTINGS, fake_variant_id


@dataclass(frozen=True)
class Package:
    key: str
    product_id: str
    name_ar: str
    name_en: str
    shopify_variant_id: str | None
    floor_rule: FloorRule
    auto_bookable: bool
    detail_media_id: str | None
    required_fields: tuple[str, ...]
    rules: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True)
class Addon:
    key: str
    applies_to: tuple[str, ...]
    name_ar: str
    name_en: str
    shopify_variant_id: str | None
    max_qty: int | None
    escalate: bool
    notes: str | None = None


@dataclass
class Catalog:
    packages: dict[str, Package]
    addons: dict[str, Addon]
    settings: dict[str, Any]
    area_aliases: dict[str, UUID] = field(default_factory=dict)  # normalised alias → zone id

    # ---- lookups --------------------------------------------------------
    def package(self, key: str) -> Package:
        try:
            return self.packages[key]
        except KeyError:
            raise UnknownPackageError(key) from None

    def by_product_id(self, product_id: str) -> Package | None:
        return next((p for p in self.packages.values() if p.product_id == product_id), None)

    def addons_for(self, package_key: str) -> list[Addon]:
        return [a for a in self.addons.values() if package_key in a.applies_to]

    def auto_bookable(self) -> list[Package]:
        return [p for p in self.packages.values() if p.auto_bookable]

    def setting(self, key: str) -> Any:
        return self.settings[key]

    # ---- builders -------------------------------------------------------
    @classmethod
    def from_seed(cls, fake_variants: bool = True) -> Catalog:
        """Seed data; with fake_variants every package/add-on gets a fake Shopify variant id
        matching FakeShopifyClient prices."""
        packages = {
            row["key"]: Package(
                key=row["key"],
                product_id=row["product_id"],
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                shopify_variant_id=fake_variant_id(row["key"]) if fake_variants else None,
                floor_rule=FloorRule(row["floor_rule"]),
                auto_bookable=row["auto_bookable"],
                detail_media_id=row["detail_media_id"],
                required_fields=tuple(row["required_fields"]),
                rules=row["rules"],
            )
            for row in CATALOG
        }
        addons = {
            row["key"]: Addon(
                key=row["key"],
                applies_to=tuple(row["applies_to"]),
                name_ar=row["name_ar"],
                name_en=row["name_en"],
                shopify_variant_id=fake_variant_id(row["key"])
                if fake_variants
                else row["shopify_variant_id"],
                max_qty=row["max_qty"],
                escalate=row["escalate"],
                notes=row["notes"],
            )
            for row in ADDONS
        }
        return cls(packages=packages, addons=addons, settings=dict(SETTINGS))


class UnknownPackageError(KeyError):
    pass


async def load_catalog(session: AsyncSession) -> Catalog:
    pkg_rows = (
        (
            await session.execute(
                text(
                    "select key, product_id, name_ar, name_en, shopify_variant_id, floor_rule, auto_bookable, "
                    "detail_media_id, required_fields, rules from bot.catalog order by sort_order"
                )
            )
        )
        .mappings()
        .all()
    )
    addon_rows = (
        (
            await session.execute(
                text(
                    "select key, applies_to, name_ar, name_en, shopify_variant_id, max_qty, escalate, notes "
                    "from bot.catalog_addons order by key"
                )
            )
        )
        .mappings()
        .all()
    )
    setting_rows = (await session.execute(text("select key, value from bot.settings"))).all()
    alias_rows = (
        await session.execute(text("select alias, delivery_zone_id from bot.area_aliases"))
    ).all()

    packages = {
        r["key"]: Package(
            key=r["key"],
            product_id=r["product_id"],
            name_ar=r["name_ar"],
            name_en=r["name_en"],
            shopify_variant_id=r["shopify_variant_id"],
            floor_rule=FloorRule(r["floor_rule"]),
            auto_bookable=r["auto_bookable"],
            detail_media_id=r["detail_media_id"],
            required_fields=tuple(r["required_fields"]),
            rules=r["rules"],
        )
        for r in pkg_rows
    }
    addons = {
        r["key"]: Addon(
            key=r["key"],
            applies_to=tuple(r["applies_to"]),
            name_ar=r["name_ar"],
            name_en=r["name_en"],
            shopify_variant_id=r["shopify_variant_id"],
            max_qty=r["max_qty"],
            escalate=r["escalate"],
            notes=r["notes"],
        )
        for r in addon_rows
    }
    return Catalog(
        packages=packages,
        addons=addons,
        settings={k: v for k, v in setting_rows},
        area_aliases={alias: zone for alias, zone in alias_rows},
    )
