import json
from decimal import Decimal

import httpx
import pytest

from app.catalog import Catalog
from app.clients.shopify import FakeShopifyClient, RealShopifyClient
from app.pricing.catalog import PriceBook
from app.pricing.quote import build_quote, deema_instalment, fmt
from app.seed.data import fake_shopify_prices, fake_variant_id


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def cat():
    return Catalog.from_seed()


@pytest.fixture
def book(cat):
    return PriceBook(FakeShopifyClient(fake_shopify_prices()), cat)


def draft(**kw):
    base = {"package": "stand_dafwa", "delivery": {"area": "السالمية", "fee": "3"}}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    ("value", "text"),
    [("38", "38"), ("38.000", "38"), ("38.500", "38.5"), ("3.250", "3.25"), ("0.1", "0.1")],
)
def test_fmt(value, text):
    assert fmt(Decimal(value)) == text


async def test_simple_bill(cat, book):
    q = await build_quote(cat, book, draft())
    assert q.status == "ok"
    assert (
        q.text
        == "ستاند دفوة 38 دك\nتوصيل السالمية 3 دك\n\nالإجمالي: 41 دك\nمع ديمه الحساب: 10.25 دك"
    )
    assert q.total == 41 and q.deema == Decimal("10.25")


async def test_bill_with_addons_and_trays(cat, book):
    trays = [
        {"type": "chocolate", "supplier": "nobles"},
        {"type": "sweets", "supplier": "house_28"},
        {"type": "sweets", "supplier": "host"},  # savory → sweets: free, not printed
        {"type": "chocolate", "supplier": "milagro"},  # extra chocolate tray 16
    ]
    q = await build_quote(
        cat,
        book,
        draft(package="diyafa_mawj", trays=trays, delivery={"area": "الخيران", "fee": "10"}),
    )
    assert q.status == "ok", q.problems
    assert q.text.splitlines() == [
        "ضيافة موج 60 دك",
        "توصيل الخيران 10 دك",
        "صينية نص كيلو حلو كاكاو 16 دك",
        "",
        "الإجمالي: 86 دك",
        "مع ديمه الحساب: 21.5 دك",
    ]


async def test_cups_qty(cat, book):
    q = await build_quote(cat, book, draft(addons=[{"key": "cups_30", "qty": 1}]))
    assert "إضافة 30 كوب 6 دك" in q.text and q.total == 47


async def test_deema_line_only_when_formula_set(cat, book):
    assert cat.settings["deema_formula"] == {"installments": 4}  # client: Deema = 4 instalments
    q = await build_quote(cat, book, draft())
    assert q.text.endswith("الإجمالي: 41 دك\nمع ديمه الحساب: 10.25 دك")
    cat.settings["deema_formula"] = None
    assert "ديمه" not in (await build_quote(cat, book, draft())).text
    with pytest.raises(ValueError):
        deema_instalment(Decimal(41), {"weird": True})


async def test_incomplete_and_needs_owner(cat, book):
    assert (await build_quote(cat, book, {"package": "stand_dafwa"})).status == "incomplete"
    hostess = await build_quote(cat, book, draft(addons=[{"key": "hostess", "qty": 1}]))
    assert hostess.status == "needs_owner" and "owner_addon:hostess" in hostess.problems
    tawziat = await build_quote(cat, book, draft(package="stand_tawziat"))
    assert tawziat.status == "needs_owner"
    no_prices = PriceBook(FakeShopifyClient({}), cat)
    q = await build_quote(cat, no_prices, draft())
    assert q.status == "needs_owner" and "price_unknown:stand_dafwa" in q.problems
    assert q.to_tool_output()["status"] == "needs_owner" and "text" not in q.to_tool_output()


async def test_pricebook_cache_ttl(cat):
    shop = FakeShopifyClient(fake_shopify_prices())
    clock = Clock()
    book = PriceBook(shop, cat, ttl_seconds=600, clock=clock)
    await book.prices()
    await book.prices()
    assert shop.calls == 1
    clock.t = 601
    await book.prices()
    assert shop.calls == 2


async def test_verify_reports_mismatch_and_missing(cat):
    prices = fake_shopify_prices()
    prices[fake_variant_id("stand_naseem")] = Decimal("40")
    del prices[fake_variant_id("hostess")]
    issues = {(i.key, i.kind) for i in await PriceBook(FakeShopifyClient(prices), cat).verify()}
    assert issues == {("stand_naseem", "mismatch"), ("hostess", "not_in_shopify")}

    unmapped = Catalog.from_seed(fake_variants=False)
    issues = await PriceBook(FakeShopifyClient({}), unmapped).verify()
    kinds = {i.kind for i in issues}
    assert kinds == {"no_variant"}
    assert "swap_savory_to_sweets" not in {i.key for i in issues}  # free: no variant needed


async def test_real_shopify_client_parses_graphql():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.headers["X-Shopify-Access-Token"], body["variables"]))
        if len(seen) == 1:
            return httpx.Response(503)  # retried
        return httpx.Response(
            200,
            json={
                "data": {
                    "nodes": [
                        {"id": "gid://shopify/ProductVariant/111", "price": "38.000"},
                        None,
                    ]
                }
            },
        )

    client = RealShopifyClient("x.myshopify.com", "tok", transport=httpx.MockTransport(handler))
    prices = await client.get_variant_prices(["111", "222"])
    await client.aclose()
    assert prices == {"111": Decimal("38.000")}
    assert seen[-1] == (
        "tok",
        {"ids": ["gid://shopify/ProductVariant/111", "gid://shopify/ProductVariant/222"]},
    )


async def test_real_shopify_client_gives_up_after_retries():
    client = RealShopifyClient(
        "x.myshopify.com", "tok", transport=httpx.MockTransport(lambda r: httpx.Response(500))
    )
    with pytest.raises(RuntimeError, match="shopify request failed"):
        await client.get_variant_prices(["1"])
    await client.aclose()
