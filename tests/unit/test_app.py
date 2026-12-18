from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.sqlutil import split_sql


def test_health_reports_db_down_without_failing():
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://nobody:x@127.0.0.1:1/none",
        use_fake_clients=True,
    )
    with TestClient(create_app(settings)) as client:
        r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["database"] == "error" and body["status"] == "degraded"
    assert body["fake_clients"] is True


def test_settings_fallback_urls():
    s = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://a@h/db",
        migration_database_url=None,
        listen_database_url=None,
    )
    assert s.effective_migration_url == s.database_url == s.effective_listen_url
    s2 = Settings(_env_file=None, database_url="x", migration_database_url="m")
    assert s2.effective_migration_url == "m"


def test_split_sql_keeps_dollar_blocks():
    script = """
    create table a (x int); -- comment; with semicolon
    do $$ begin perform 1; perform 2; end $$;
    select 1
    """
    parts = split_sql(script)
    assert len(parts) == 3
    assert parts[1].startswith("do $$") and parts[1].endswith("end $$")


def test_staging_dry_run_uses_the_database_and_fakes_the_outside():
    import pytest
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.clients.factory import build_clients
    from app.clients.whatsapp import FakeWhatsAppClient
    from app.config import Settings
    from app.repositories.postgres_booking import PostgresBookingRepository

    sessions = async_sessionmaker(create_async_engine("postgresql+asyncpg://x:y@localhost:1/z"))
    s = Settings(
        _env_file=None, app_env="staging", use_fake_clients=False, fake_external_clients=True
    )
    clients = build_clients(s, sessions)
    assert isinstance(clients.booking, PostgresBookingRepository)
    assert isinstance(clients.whatsapp, FakeWhatsAppClient)
    with pytest.raises(RuntimeError, match="staging only"):
        build_clients(s.model_copy(update={"app_env": "prod"}), sessions)


def test_staging_dry_run_can_use_real_whatsapp():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.clients.factory import build_clients
    from app.clients.whatsapp import RealWhatsAppClient
    from app.config import Settings

    sessions = async_sessionmaker(create_async_engine("postgresql+asyncpg://x:y@localhost:1/z"))
    s = Settings(_env_file=None, app_env="staging", use_fake_clients=False, fake_external_clients=True,
                 whatsapp_token="t", whatsapp_phone_number_id="1")  # fmt: skip
    assert isinstance(build_clients(s, sessions).whatsapp, RealWhatsAppClient)


def test_staging_understands_voice_notes_once_a_key_is_set():
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.clients.factory import build_clients
    from app.clients.transcriber import FakeTranscriber, RealTranscriber
    from app.config import Settings

    sessions = async_sessionmaker(create_async_engine("postgresql+asyncpg://x:y@localhost:1/z"))
    s = Settings(
        _env_file=None, app_env="staging", use_fake_clients=False, fake_external_clients=True
    )
    assert isinstance(build_clients(s, sessions).transcriber, FakeTranscriber)
    s = s.model_copy(update={"transcription_api_key": SecretStr("k")})
    assert isinstance(build_clients(s, sessions).transcriber, RealTranscriber)
