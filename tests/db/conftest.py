import os

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

BOT_URL = os.getenv("TEST_DATABASE_URL")
ADMIN_URL = os.getenv("TEST_ADMIN_DATABASE_URL")

pytestmark = pytest.mark.db


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/db" in str(item.fspath):
            item.add_marker(pytest.mark.db)
            if not BOT_URL:
                item.add_marker(
                    pytest.mark.skip(
                        reason="TEST_DATABASE_URL not set (run `make up` then `make test-db`)"
                    )
                )


@pytest.fixture
async def bot_engine() -> AsyncEngine:
    engine = create_async_engine(BOT_URL, connect_args={"statement_cache_size": 0})
    yield engine
    await engine.dispose()
