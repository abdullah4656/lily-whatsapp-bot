"""python -m app.pricing.sync_area_aliases

Fills bot.area_aliases from public.delivery_zones + AREA_ALIASES (normalised).
Safe to re-run: rebuilds the generated aliases; zone ids come from the live table,
so the same command works locally and on Supabase. Runs as lily_bot (DATABASE_URL).
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.pricing.area_alias_data import AREA_ALIASES
from app.pricing.delivery import DeliveryMatcher
from app.pricing.normalise import normalise_area
from app.repositories.postgres_booking import PostgresBookingRepository


async def sync(url: str) -> dict:
    engine = create_async_engine(url, connect_args={"statement_cache_size": 0})
    zones = await PostgresBookingRepository(async_sessionmaker(engine)).get_delivery_zones()
    matcher = DeliveryMatcher(zones)
    collisions = matcher.collisions()
    if collisions:
        raise SystemExit(f"alias collisions, fix area_alias_data.py: {collisions}")

    names = {z.area_name for z in zones}
    rows = {}
    for z in zones:
        for alias in [z.area_name, *AREA_ALIASES.get(z.area_name, [])]:
            rows[normalise_area(alias)] = z.id

    async with engine.begin() as conn:
        await conn.execute(text("delete from bot.area_aliases"))
        for alias, zone_id in sorted(rows.items()):
            await conn.execute(
                text(
                    "insert into bot.area_aliases (delivery_zone_id, alias) values (cast(:z as uuid), :a)"
                ),
                {"z": zone_id, "a": alias},
            )
    await engine.dispose()
    return {
        "zones": len(zones),
        "aliases": len(rows),
        "zones_without_extra_aliases": sorted(names - set(AREA_ALIASES)),
        "alias_keys_not_in_zones": sorted(set(AREA_ALIASES) - names),
    }


def main() -> None:
    report = asyncio.run(sync(get_settings().database_url))
    for k, v in report.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
