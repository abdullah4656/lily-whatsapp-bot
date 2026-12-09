"""PriceBook: live Shopify prices for packages and add-ons, cached 10 minutes (spec §3.2).

The checkout charges Shopify prices, so the bill must use them too. Nothing here invents a
price: a package / add-on without a Shopify variant, or one Shopify does not return, has no price.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from app.catalog import Catalog
from app.clients.shopify import ShopifyClient
from app.seed.data import EXPECTED_PRICES


@dataclass(frozen=True)
class PriceIssue:
    key: str
    kind: str  # no_variant | not_in_shopify | mismatch
    expected: Decimal | None = None
    shopify: Decimal | None = None

    def __str__(self) -> str:
        if self.kind == "no_variant":
            return f"{self.key}: no Shopify variant mapped [TODO-CLIENT: create variant / map it]"
        if self.kind == "not_in_shopify":
            return f"{self.key}: variant not returned by Shopify"
        return f"{self.key}: Shopify {self.shopify} vs expected {self.expected}"


class PriceBook:
    def __init__(
        self,
        shopify: ShopifyClient,
        catalog: Catalog,
        ttl_seconds: float = 600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.shopify = shopify
        self.catalog = catalog
        self.ttl = ttl_seconds
        self.clock = clock
        self._cache: dict[str, Decimal] | None = None
        self._loaded_at = 0.0

    def _variants(self) -> dict[str, str]:
        """key → variant id, for every package and add-on that has one."""
        out = {
            p.key: p.shopify_variant_id
            for p in self.catalog.packages.values()
            if p.shopify_variant_id
        }
        out |= {
            a.key: a.shopify_variant_id
            for a in self.catalog.addons.values()
            if a.shopify_variant_id
        }
        return out

    async def prices(self) -> dict[str, Decimal]:
        if self._cache is not None and self.clock() - self._loaded_at < self.ttl:
            return self._cache
        variants = self._variants()
        by_variant = await self.shopify.get_variant_prices(sorted(set(variants.values())))
        self._cache = {key: by_variant[v] for key, v in variants.items() if v in by_variant}
        self._loaded_at = self.clock()
        return self._cache

    async def price(self, key: str) -> Decimal | None:
        return (await self.prices()).get(key)

    def invalidate(self) -> None:
        self._cache = None

    async def verify(self) -> list[PriceIssue]:
        """Compare live Shopify prices with the expected list (spec §3.3): report, never fix."""
        variants = self._variants()
        live = await self.prices()
        issues: list[PriceIssue] = []
        for key, expected in EXPECTED_PRICES.items():
            if key not in variants:
                if expected != 0:
                    issues.append(PriceIssue(key, "no_variant", expected))
            elif key not in live:
                issues.append(PriceIssue(key, "not_in_shopify", expected))
            elif live[key] != expected:
                issues.append(PriceIssue(key, "mismatch", expected, live[key]))
        return issues
