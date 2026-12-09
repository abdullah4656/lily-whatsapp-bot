"""Load the live exports (docs/client/*_rows.csv) into STAGING. Never runs against live.

    uv run python scripts/staging/load_csv.py

Replaces public.products / delivery_zones / blocked_slots on staging with the CSV rows, keeps
the ids (so blocked_slots and Shopify mappings line up), and removes the placeholder products.
Also points bot.catalog at the real ids (app/seed/data.py). Afterwards run
`python -m app.pricing.sync_area_aliases` (zone ids are new on a fresh staging).
Runs in one transaction: all or nothing.
"""

from __future__ import annotations

import asyncio
import csv
import os
import sys
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.seed.data import CATALOG  # noqa: E402

LIVE_REF = "adcjzrstjrdxzfobcfbl"
DIR = Path("docs/client")

# column -> SQL type; empty CSV cells become NULL
TABLES = {
    "products": {
        "id": "text", "name": "text", "shopify_product_id": "text", "shopify_handle": "text",
        "shopify_image": "text", "linked_product_id": "text", "is_active": "boolean",
        "created_at": "timestamptz", "is_bookable": "boolean",
    },
    "delivery_zones": {
        "id": "uuid", "governorate": "text", "area_name": "text", "price": "numeric",
        "is_active": "boolean", "sort_order": "integer", "created_at": "timestamptz",
    },
    "blocked_slots": {
        "id": "uuid", "product_id": "text", "block_date": "date", "slot": "text",
        "reason": "text", "created_at": "timestamptz",
    },
}  # fmt: skip


def rows(table: str) -> list[dict[str, str | None]]:
    with (DIR / f"{table}_rows.csv").open(newline="", encoding="utf-8-sig") as f:
        return [{k: (v if v != "" else None) for k, v in r.items()} for r in csv.DictReader(f)]


async def insert(conn: asyncpg.Connection, table: str, data: list[dict]) -> None:
    cols = TABLES[table]
    names = ", ".join(cols)
    values = ", ".join(f"${i}::text::{t}" for i, t in enumerate(cols.values(), 1))
    await conn.executemany(
        f"insert into public.{table} ({names}) values ({values})",
        [[r.get(c) for c in cols] for r in data],
    )


async def main() -> None:
    url, ref = os.environ["STAGING_DATABASE_URL"], os.environ["STAGING_PROJECT_REF"]
    if ref == LIVE_REF or LIVE_REF in url or ref not in url:
        sys.exit("REFUSING: not the staging project.")
    products, zones, blocked = rows("products"), rows("delivery_zones"), rows("blocked_slots")
    conn = await asyncpg.connect(url, statement_cache_size=0)
    try:
        async with conn.transaction():
            # blocked_slots and zones are plain copies of live
            await conn.execute("delete from public.blocked_slots")
            await conn.execute("delete from public.delivery_zones")
            await insert(conn, "delivery_zones", zones)

            ids = [p["id"] for p in products]
            # placeholders (and test leftovers on them) go first: they share Shopify ids
            await conn.execute("delete from public.bookings where product_id <> all($1)", ids)
            await conn.execute("delete from public.products where id <> all($1)", ids)
            # products: upsert without links first (self-FK), then set links, then drop the rest
            first = [{**p, "linked_product_id": None} for p in products]
            cols = TABLES["products"]
            sets = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "id")
            await conn.executemany(
                f"insert into public.products ({', '.join(cols)}) values "
                f"({', '.join(f'${i}::text::{t}' for i, t in enumerate(cols.values(), 1))}) "
                f"on conflict (id) do update set {sets}",
                [[r.get(c) for c in cols] for r in first],
            )
            await conn.executemany(
                "update public.products set linked_product_id = $2 where id = $1",
                [(p["id"], p["linked_product_id"]) for p in products],
            )
            await insert(conn, "blocked_slots", blocked)
            missing = {c["product_id"] for c in CATALOG} - set(ids)
            if missing:
                raise SystemExit(f"catalog points at products not in the export: {missing}")
            await conn.executemany(
                "update bot.catalog set product_id = $2, shopify_product_id = $3 where key = $1",
                [(c["key"], c["product_id"], c["shopify_product_id"]) for c in CATALOG],
            )
        for t in TABLES:
            print(f"{t}: {await conn.fetchval(f'select count(*) from public.{t}')}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
