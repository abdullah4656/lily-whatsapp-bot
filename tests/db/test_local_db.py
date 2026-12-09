"""Run against the docker Postgres after `alembic upgrade head` and `python -m app.seed`."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.models import Base


async def _scalar(engine, sql):
    async with engine.connect() as conn:
        return await conn.scalar(text(sql))


async def test_lily_bot_reads_allowed_public_objects(bot_engine):
    assert await _scalar(bot_engine, "select count(*) from public.delivery_zones") == 131
    assert await _scalar(bot_engine, "select count(*) from public.products") >= 7
    await _scalar(bot_engine, "select count(*) from public.blocked_slots")
    await _scalar(bot_engine, "select count(*) from public.booking_slots")


@pytest.mark.parametrize("table", ["public.bookings", "public.booking_rejections"])
async def test_lily_bot_cannot_read_customer_tables(bot_engine, table):
    with pytest.raises(DBAPIError, match="permission denied"):
        await _scalar(bot_engine, f"select count(*) from {table}")


async def test_lily_bot_cannot_write_public_or_ddl(bot_engine):
    with pytest.raises(DBAPIError, match="permission denied"):
        async with bot_engine.begin() as conn:
            await conn.execute(text("update public.products set name = name"))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with bot_engine.begin() as conn:
            await conn.execute(text("create table bot.evil (x int)"))


async def test_lily_bot_reads_and_writes_bot_schema(bot_engine):
    async with bot_engine.begin() as conn:
        await conn.execute(text("insert into bot.conversations (phone) values ('+96500000000')"))
        assert (
            await conn.scalar(
                text("select mode from bot.conversations where phone = '+96500000000'")
            )
            == "bot"
        )
        await conn.execute(text("delete from bot.conversations where phone = '+96500000000'"))


async def test_models_match_database(bot_engine):
    async with bot_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "select table_name, column_name from information_schema.columns where table_schema = 'bot'"
                )
            )
        ).all()
    db_cols: dict[str, set[str]] = {}
    for table, col in rows:
        db_cols.setdefault(table, set()).add(col)
    for table in Base.metadata.sorted_tables:
        assert {c.name for c in table.columns} == db_cols.get(table.name), table.name


async def test_seed_present_and_catalog_points_at_products(bot_engine):
    assert await _scalar(bot_engine, "select count(*) from bot.catalog") == 7
    assert (
        await _scalar(bot_engine, "select value from bot.settings where key = 'bot_mode'")
        == "draft"
    )
    missing = await _scalar(
        bot_engine,
        """
        select count(*) from bot.catalog c
        left join public.products p on p.id = c.product_id where p.id is null""",
    )
    assert missing == 0


async def test_postgres_repository_reads(bot_engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.repositories.postgres_booking import PostgresBookingRepository

    repo = PostgresBookingRepository(async_sessionmaker(bot_engine))
    products = {p.id: p for p in await repo.get_products()}
    assert products["product-8811194548421"].linked_product_id == "product-8811194319045"
    assert products["product-8811194548421"].shopify_product_id == "8811194548421"
    zones = await repo.get_delivery_zones()
    assert len(zones) == 131
    assert {z.price for z in zones} == {3, 5, 7, 10}


async def test_duplicate_zone_copies_collapse_to_the_oldest(bot_engine):
    """Live has every area 8 times. Identical copies are one zone; a copy with another price
    stays separate (the alias sync then refuses to guess)."""
    import os

    import asyncpg
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.repositories.postgres_booking import PostgresBookingRepository

    repo = PostgresBookingRepository(async_sessionmaker(bot_engine))
    admin = await asyncpg.connect(os.environ["TEST_ADMIN_DATABASE_URL"].replace("+asyncpg", ""))
    area = "منطقة اختبار مكررة"
    try:
        ids = [
            await admin.fetchval(
                "insert into public.delivery_zones (governorate, area_name, price, is_active,"
                " sort_order, created_at) values ('اختبار', $1, $2, true, 999, $3::text::timestamptz) returning id::text",
                area,
                price,
                f"2026-0{month}-01T00:00:00Z",
            )  # fmt: skip
            for price, month in ((3, 5), (3, 4), (3, 6))
        ]
        mine = [z for z in await repo.get_delivery_zones() if z.area_name == area]
        assert [z.id for z in mine] == [ids[1]]  # the oldest copy

        await admin.execute(
            "insert into public.delivery_zones (governorate, area_name, price, is_active, sort_order)"
            " values ('اختبار', $1, 5, true, 999)",
            area,
        )
        mine = [z for z in await repo.get_delivery_zones() if z.area_name == area]
        assert sorted(z.price for z in mine) == [3, 5]
    finally:
        await admin.execute("delete from public.delivery_zones where area_name = $1", area)
        await admin.close()
