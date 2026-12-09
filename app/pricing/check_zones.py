"""python -m app.pricing.check_zones [--cart PATH] [--schema-sql PATH | DB from DATABASE_URL]

Compares public.delivery_zones with DELIVERY_DATA in the theme's cart-v.js (spec §3.3)
and prints every difference: areas only on one side, fee mismatches, governorate mismatches.
Exit code 1 when they differ.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from decimal import Decimal
from pathlib import Path

GOV_KEYS = {
    "capital": "محافظة العاصمة",
    "ahmadi": "محافظة الأحمدي",
    "jahra": "محافظة الجهراء",
    "farwaniya": "محافظة الفروانية",
    "hawalli": "محافظة حولي",
    "mubarak": "محافظة مبارك الكبير",
}
DEFAULT_REF = Path("docs/reference/lily-service-project")

Zones = dict[tuple[str, str], Decimal]  # (governorate, area) → fee


def parse_cart(path: Path) -> Zones:
    src = path.read_text(encoding="utf-8")
    block = re.search(r"var DELIVERY_DATA = \{(.*?)\n  \};", src, re.S)
    if not block:
        raise SystemExit(f"DELIVERY_DATA not found in {path}")
    zones: Zones = {}
    for gov_key, body in re.findall(r"(\w+):\s*\{(.*?)\}", block.group(1), re.S):
        gov = GOV_KEYS.get(gov_key, gov_key)
        for area, fee in re.findall(r"'([^']+)'\s*:\s*(\d+(?:\.\d+)?)", body):
            zones[(gov, area)] = Decimal(fee)
    return zones


def parse_schema_sql(path: Path) -> Zones:
    src = path.read_text(encoding="utf-8")
    return {
        (gov, area): Decimal(fee)
        for gov, area, fee in re.findall(r"\('([^']+)',\s*'([^']+)',\s*(\d+\.\d+),\s*\d+\)", src)
    }


async def load_db(url: str) -> Zones:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.repositories.postgres_booking import PostgresBookingRepository

    engine = create_async_engine(url, connect_args={"statement_cache_size": 0})
    zones = await PostgresBookingRepository(async_sessionmaker(engine)).get_delivery_zones()
    await engine.dispose()
    return {(z.governorate, z.area_name): Decimal(z.price) for z in zones}


def compare(db: Zones, cart: Zones) -> list[str]:
    issues: list[str] = []
    db_by_area = {a: (g, f) for (g, a), f in db.items()}
    cart_by_area = {a: (g, f) for (g, a), f in cart.items()}
    for area in sorted(set(db_by_area) - set(cart_by_area)):
        issues.append(
            f"only in delivery_zones: {area} ({db_by_area[area][0]}, {db_by_area[area][1]:f})"
        )
    for area in sorted(set(cart_by_area) - set(db_by_area)):
        issues.append(
            f"only in cart-v.js: {area} ({cart_by_area[area][0]}, {cart_by_area[area][1]:f})"
        )
    for area in sorted(set(db_by_area) & set(cart_by_area)):
        (dg, df), (cg, cf) = db_by_area[area], cart_by_area[area]
        if df != cf:
            issues.append(
                f"fee differs for {area}: delivery_zones {df.normalize():f} vs cart-v.js {cf.normalize():f}"
            )
        if dg != cg:
            issues.append(f"governorate differs for {area}: delivery_zones {dg} vs cart-v.js {cg}")
    return issues


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cart", type=Path, default=DEFAULT_REF / "cart-v.js")
    parser.add_argument(
        "--schema-sql", type=Path, help="read zones from the schema seed instead of the DB"
    )
    args = parser.parse_args()

    cart = parse_cart(args.cart)
    if args.schema_sql:
        db, source = parse_schema_sql(args.schema_sql), str(args.schema_sql)
    else:
        from app.config import get_settings

        db, source = asyncio.run(load_db(get_settings().database_url)), "database"
    issues = compare(db, cart)
    print(f"delivery_zones ({source}): {len(db)} areas | cart-v.js: {len(cart)} areas")
    for line in issues:
        print(" -", line)
    print("no differences" if not issues else f"{len(issues)} difference(s)")
    sys.exit(1 if issues else 0)


if __name__ == "__main__":
    main()
