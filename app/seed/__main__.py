"""python -m app.seed — idempotent seed of schema bot.

catalog / catalog_addons / media: upserted (descriptive columns refreshed; product_id,
variant ids and wa_media_id are kept once set, so real mappings are never overwritten).
settings: inserted only if missing (owner changes are never overwritten).
"""

from __future__ import annotations

import asyncio
import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.seed.data import ADDONS, CATALOG, MEDIA, SETTINGS

CATALOG_SQL = text("""
insert into bot.catalog (key, product_id, name_ar, name_en, shopify_product_id, floor_rule,
    auto_bookable, detail_media_id, required_fields, rules, sort_order)
values (:key, :product_id, :name_ar, :name_en, :shopify_product_id, :floor_rule,
    :auto_bookable, :detail_media_id, cast(:required_fields as jsonb), cast(:rules as jsonb), :sort_order)
on conflict (key) do update set
    name_ar = excluded.name_ar, name_en = excluded.name_en,
    shopify_product_id = coalesce(bot.catalog.shopify_product_id, excluded.shopify_product_id),
    floor_rule = excluded.floor_rule, auto_bookable = excluded.auto_bookable,
    detail_media_id = excluded.detail_media_id, required_fields = excluded.required_fields,
    rules = excluded.rules, sort_order = excluded.sort_order, updated_at = now()
""")

ADDON_SQL = text("""
insert into bot.catalog_addons (key, applies_to, name_ar, name_en, shopify_variant_id, max_qty, escalate, notes)
values (:key, :applies_to, :name_ar, :name_en, :shopify_variant_id, :max_qty, :escalate, :notes)
on conflict (key) do update set
    applies_to = excluded.applies_to, name_ar = excluded.name_ar, name_en = excluded.name_en,
    shopify_variant_id = coalesce(bot.catalog_addons.shopify_variant_id, excluded.shopify_variant_id),
    max_qty = excluded.max_qty, escalate = excluded.escalate, notes = excluded.notes, updated_at = now()
""")

MEDIA_SQL = text("""
insert into bot.media (id, file_name, mime, caption_ar, note)
values (:id, :file_name, :mime, :caption_ar, :note)
on conflict (id) do update set
    file_name = excluded.file_name, mime = excluded.mime,
    caption_ar = coalesce(bot.media.caption_ar, excluded.caption_ar), note = excluded.note
""")

SETTINGS_SQL = text("""
insert into bot.settings (key, value) values (:key, cast(:value as jsonb))
on conflict (key) do nothing
""")


async def seed(url: str) -> dict[str, int]:
    engine = create_async_engine(url, connect_args={"statement_cache_size": 0})
    async with engine.begin() as conn:
        for row in CATALOG:
            await conn.execute(
                CATALOG_SQL,
                {
                    **{
                        k: row[k]
                        for k in (
                            "key",
                            "product_id",
                            "name_ar",
                            "name_en",
                            "shopify_product_id",
                            "floor_rule",
                            "auto_bookable",
                            "detail_media_id",
                            "sort_order",
                        )
                    },
                    "required_fields": json.dumps(row["required_fields"], ensure_ascii=False),
                    "rules": json.dumps(row["rules"], ensure_ascii=False),
                },
            )
        for row in ADDONS:
            await conn.execute(
                ADDON_SQL,
                {
                    k: row[k]
                    for k in (
                        "key",
                        "applies_to",
                        "name_ar",
                        "name_en",
                        "shopify_variant_id",
                        "max_qty",
                        "escalate",
                        "notes",
                    )
                },
            )
        for row in MEDIA:
            await conn.execute(
                MEDIA_SQL, {k: row[k] for k in ("id", "file_name", "mime", "caption_ar", "note")}
            )
        for key, value in SETTINGS.items():
            await conn.execute(
                SETTINGS_SQL, {"key": key, "value": json.dumps(value, ensure_ascii=False)}
            )
    await engine.dispose()
    return {
        "catalog": len(CATALOG),
        "addons": len(ADDONS),
        "media": len(MEDIA),
        "settings": len(SETTINGS),
    }


def main() -> None:
    counts = asyncio.run(seed(get_settings().effective_migration_url))
    print("seeded:", counts)


if __name__ == "__main__":
    main()
