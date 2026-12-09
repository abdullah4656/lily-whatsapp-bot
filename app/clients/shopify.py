"""ShopifyClient: read-only Admin API (variant prices, products). Prices are cached by PriceBook."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

from app.logging import log


@dataclass(frozen=True)
class ShopifyVariant:
    id: str
    title: str
    price: Decimal


@dataclass(frozen=True)
class ShopifyProduct:
    id: str
    title: str
    handle: str
    tags: tuple[str, ...]
    variants: tuple[ShopifyVariant, ...] = field(default_factory=tuple)


class ShopifyClient(ABC):
    @abstractmethod
    async def get_variant_prices(self, variant_ids: list[str]) -> dict[str, Decimal]:
        """Returns {variant_id: price}. Unknown ids are left out."""

    @abstractmethod
    async def get_products(self) -> list[ShopifyProduct]: ...


class FakeShopifyClient(ShopifyClient):
    def __init__(
        self, prices: dict[str, Decimal] | None = None, products: list[ShopifyProduct] | None = None
    ) -> None:
        self.prices = dict(prices or {})
        self.products = list(products or [])
        self.calls = 0

    async def get_variant_prices(self, variant_ids: list[str]) -> dict[str, Decimal]:
        self.calls += 1
        return {v: self.prices[v] for v in variant_ids if v in self.prices}

    async def get_products(self) -> list[ShopifyProduct]:
        return list(self.products)


def _numeric_id(gid: str) -> str:
    return gid.rsplit("/", 1)[-1]


_VARIANTS_QUERY = """
query VariantPrices($ids: [ID!]!) {
  nodes(ids: $ids) { ... on ProductVariant { id price } }
}"""

_PRODUCTS_QUERY = """
query Products($cursor: String) {
  products(first: 100, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes { id title handle tags variants(first: 50) { nodes { id title price } } }
  }
}"""


class RealShopifyClient(ShopifyClient):
    """GraphQL Admin API with a read-only token. 2 retries on network errors / 5xx / 429."""

    def __init__(
        self,
        store_domain: str,
        token: str,
        api_version: str = "2026-10",
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"https://{store_domain}/admin/api/{api_version}/graphql.json"
        self._client = httpx.AsyncClient(
            timeout=timeout,
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
            transport=transport,
        )

    async def _query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(3):
            try:
                r = await self._client.post(
                    self._url, json={"query": query, "variables": variables}
                )
                if r.status_code in (429,) or r.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"shopify {r.status_code}", request=r.request, response=r
                    )
                r.raise_for_status()
                body = r.json()
                if body.get("errors"):
                    raise RuntimeError(f"shopify graphql errors: {body['errors']}")
                return body["data"]
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last = exc
                log.warning("shopify_retry", attempt=attempt + 1, error=str(exc))
        raise RuntimeError(f"shopify request failed: {last}") from last

    async def get_variant_prices(self, variant_ids: list[str]) -> dict[str, Decimal]:
        prices: dict[str, Decimal] = {}
        ids = [f"gid://shopify/ProductVariant/{v}" for v in variant_ids]
        for i in range(0, len(ids), 100):
            data = await self._query(_VARIANTS_QUERY, {"ids": ids[i : i + 100]})
            for node in data["nodes"]:
                if node and "price" in node:
                    prices[_numeric_id(node["id"])] = Decimal(str(node["price"]))
        return prices

    async def get_products(self) -> list[ShopifyProduct]:
        products: list[ShopifyProduct] = []
        cursor = None
        while True:
            data = (await self._query(_PRODUCTS_QUERY, {"cursor": cursor}))["products"]
            for p in data["nodes"]:
                products.append(
                    ShopifyProduct(
                        id=_numeric_id(p["id"]),
                        title=p["title"],
                        handle=p["handle"],
                        tags=tuple(p.get("tags") or ()),
                        variants=tuple(
                            ShopifyVariant(
                                _numeric_id(v["id"]), v["title"], Decimal(str(v["price"]))
                            )
                            for v in p["variants"]["nodes"]
                        ),
                    )
                )
            if not data["pageInfo"]["hasNextPage"]:
                return products
            cursor = data["pageInfo"]["endCursor"]

    async def aclose(self) -> None:
        await self._client.aclose()
