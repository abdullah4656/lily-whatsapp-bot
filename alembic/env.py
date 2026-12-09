"""Alembic env: async, runs as the migration user, version table lives in schema bot."""

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from app.config import get_settings

SCHEMA = "bot"


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=None,
        version_table_schema=SCHEMA,
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _main() -> None:
    url = get_settings().effective_migration_url
    engine = create_async_engine(url, connect_args={"statement_cache_size": 0})
    async with engine.connect() as conn:
        # Supabase: schema "bot" is created by an admin and owned by the migration user.
        # Locally db/local creates it. Only create it here if missing (needs CREATE on db).
        exists = await conn.scalar(
            text("select 1 from pg_namespace where nspname = :s"), {"s": SCHEMA}
        )
        if not exists:
            await conn.execute(text(f"create schema {SCHEMA}"))
            await conn.commit()
        await conn.run_sync(_run)
        await conn.commit()
    await engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline mode is not supported; run against a database.")
asyncio.run(_main())
