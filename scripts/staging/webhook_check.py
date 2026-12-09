"""Repeatable checks of the order webhook DEPLOYED ON STAGING (never live).

    uv run python scripts/staging/webhook_check.py

Sends signed Shopify "orders/paid" payloads straight to the staging function and checks the
bookings rows it creates. Creates its own holds far in the future and deletes everything it made.
Exit code 0 = all checks passed.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

import asyncpg

LIVE_REF = "adcjzrstjrdxzfobcfbl"
LILY_CAKE = ("product-8811192189125", 8811192189125)
ICE_CREAM = ("new-product", 8845178962117)
MAWJ = ("product-8811191468229", 8811191468229)
ROSE = ("product-8810741563589", 8810741563589)


def load_env() -> None:
    for line in Path(".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def send(order: dict, secret: str) -> tuple[int, dict]:
    ref = os.environ["STAGING_PROJECT_REF"]
    body = json.dumps(order).encode()
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    req = urllib.request.Request(
        f"https://{ref}.supabase.co/functions/v1/shopify-order-webhook", data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Shopify-Hmac-Sha256": sig,
                 "X-Shopify-Topic": "orders/paid"})  # fmt: skip
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def order(order_id: int, product: tuple, day: date, phone: str, extra: list[dict]) -> dict:
    props = [
        {"name": "_bk_date", "value": day.isoformat()},
        {"name": "_bk_slot", "value": "evening"},
    ]
    return {"id": order_id, "name": f"#CHK{order_id}", "financial_status": "paid",
            "customer": {"first_name": "Check", "last_name": "Webhook", "phone": phone},
            "line_items": [{"id": order_id * 10, "product_id": product[1], "title": "check",
                            "quantity": 1, "price": "1.000", "properties": props + extra}]}  # fmt: skip


async def main() -> int:
    load_env()
    ref, admin_url = os.environ["STAGING_PROJECT_REF"], os.environ["STAGING_DATABASE_URL"]
    if ref == LIVE_REF or LIVE_REF in admin_url or ref not in admin_url:
        sys.exit("REFUSING: not the staging project.")
    secret = os.environ["STAGING_SHOPIFY_WEBHOOK_SECRET"]
    db = await asyncpg.connect(admin_url, statement_cache_size=0)
    base = date.today() + timedelta(days=random.randint(600, 900))  # far away: no clash
    ids = random.randint(10**8, 10**9)
    phone = f"+9655{random.randint(1000000, 9999999)}"
    results: list[tuple[str, bool, str]] = []

    async def hold(product: tuple, day: date, hold_phone: str) -> str:
        res = await db.fetchval(
            "select public.create_booking_hold($1, $2, 'evening', $3, $4, 'payment', 120)",
            product[0], day, uuid.uuid4(), hold_phone)  # fmt: skip
        return json.loads(res)["hold_id"]

    async def row(order_id: int):
        return await db.fetchrow(
            "select source, hold_id::text, preferred_time from public.bookings where shopify_order_id = $1",
            str(order_id))  # fmt: skip

    def check(name: str, ok: bool, detail: object = "") -> None:
        results.append((name, bool(ok), str(detail)))

    try:
        d1, d2, d3, d4, d5, d6 = (base + timedelta(days=i) for i in range(6))
        # 1. hold id in the order → linked, WhatsApp, preferred time
        h1 = await hold(LILY_CAKE, d1, phone)
        st, _ = send(order(ids + 1, LILY_CAKE, d1, phone, [
            {"name": "_bk_hold", "value": h1}, {"name": "_bk_source", "value": "whatsapp"},
            {"name": "_bk_time", "value": "17:30"}]), secret)  # fmt: skip
        r = await row(ids + 1)
        check("hold id → linked booking", st == 200 and r and r["hold_id"] == h1
              and r["source"] == "whatsapp" and r["preferred_time"] == "17:30", r)  # fmt: skip
        hs = await db.fetchval("select status from public.booking_holds where id = $1::uuid", h1)
        check("hold marked converted", hs == "converted", hs)
        # 2. the same order again → no second booking
        st, body = send(
            order(ids + 1, LILY_CAKE, d1, phone, [{"name": "_bk_hold", "value": h1}]), secret
        )
        n = await db.fetchval(
            "select count(*) from public.bookings where shopify_order_id = $1", str(ids + 1)
        )
        check("repeat delivery → already booked", st == 200 and n == 1, body.get("results"))
        # 3. website order → unchanged
        st, _ = send(order(ids + 3, ICE_CREAM, d2, phone, []), secret)
        r = await row(ids + 3)
        check("website order unchanged", r and r["source"] == "website" and r["hold_id"] is None, r)
        # 4. forged / garbage hold ids → treated as website orders
        send(
            order(ids + 4, MAWJ, d3, phone, [{"name": "_bk_hold", "value": str(uuid.uuid4())}]),
            secret,
        )
        r = await row(ids + 4)
        check("forged hold id ignored", r and r["source"] == "website" and r["hold_id"] is None, r)
        send(
            order(
                ids + 5,
                ROSE,
                d3,
                phone,
                [{"name": "_bk_hold", "value": "x'; drop table bookings;--"}],
            ),
            secret,
        )
        r = await row(ids + 5)
        check("garbage hold id ignored", r and r["hold_id"] is None, r)
        # 5. owner-made link (no _bk_hold): matched by product + date + slot + phone
        h5 = await hold(MAWJ, d4, phone)
        send(order(ids + 6, MAWJ, d4, phone[-8:], []), secret)
        r = await row(ids + 6)
        check(
            "owner link, same phone → linked",
            r and r["hold_id"] == h5 and r["source"] == "whatsapp",
            r,
        )
        # 6. owner-made link with another phone → rejected (the slot is held), refund list
        await hold(ROSE, d5, phone)
        st, body = send(order(ids + 7, ROSE, d5, "+96599990000", []), secret)
        rej = await db.fetchval(
            "select count(*) from public.booking_rejections where shopify_order_id = $1",
            str(ids + 7),
        )
        check(
            "owner link, other phone → rejected",
            await row(ids + 7) is None and rej == 1,
            body.get("results"),
        )
        # 7. bad signature → 401
        st, _ = send(order(ids + 8, LILY_CAKE, d6, phone, []), "wrong-secret")
        check("bad signature → 401", st == 401 and await row(ids + 8) is None, st)
    finally:
        mine = [str(ids + i) for i in range(1, 9)]
        await db.execute("delete from public.bookings where shopify_order_id = any($1)", mine)
        await db.execute(
            "delete from public.booking_rejections where shopify_order_id = any($1)", mine
        )
        await db.execute("delete from public.booking_holds where customer_phone = $1", phone)
        await db.close()

    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"   {detail}"))
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\n{len(results) - failed}/{len(results)} webhook checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
