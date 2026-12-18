"""Typed settings. Every value comes from the environment (see .env.example)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["dev", "test", "staging", "prod"] = "dev"
    log_level: str = "INFO"
    use_fake_clients: bool = True
    # Staging dry run: real database (holds, conversations, LISTEN), every outside service
    # faked (WhatsApp, Shopify, payment, transcription). Refused when APP_ENV=prod.
    fake_external_clients: bool = False

    # Database (Supabase session pooler as user lily_bot in prod; local docker Postgres in dev)
    database_url: str = "postgresql+asyncpg://lily_bot:lily_bot_dev@localhost:5432/lily"
    migration_database_url: str | None = None  # Alembic; owner of schema "bot"
    db_pool_size: int = Field(default=4, ge=1, le=10)
    db_max_overflow: int = Field(default=4, ge=0, le=10)
    listen_database_url: str | None = None  # LISTEN hold_converted; session/direct connection

    # Anthropic (Phase 4)
    anthropic_api_key: SecretStr | None = None

    # WhatsApp Cloud API (Phase 3)
    whatsapp_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_verify_token: SecretStr | None = None
    owner_whatsapp_number: str | None = None
    whatsapp_api_version: str = "v24.0"  # [TODO Phase 3 real test] confirm the Graph API version
    # Who answers a conversation turn: echo (Phase 3 test bot) | none | ai (Phase 4)
    turn_handler: str = "echo"

    # Shopify Admin API, read-only (Phase 2)
    shopify_store_domain: str | None = None
    shopify_admin_api_token: SecretStr | None = None
    shopify_api_version: str = (
        "2026-10"  # [TODO Phase 2 real test] confirm the store's supported version
    )

    # FastAPI payment server (Phase 7)
    payment_api_url: str = "https://api.lilyserve.com"
    payment_api_key: SecretStr | None = None

    # Owner API (AI Inbox), called only through the Node proxy (Phase 5)
    bot_internal_key: SecretStr | None = None
    # Background jobs (owner alerts, 15-min reminders, hold reminders/expiry) + LISTEN
    run_jobs: bool = True
    # AI Inbox (https://…/inbox): "name:scrypt$…;name2:…" from `python -m app.inbox.passwd NAME`
    inbox_users: str | None = None
    inbox_secret: SecretStr | None = (
        None  # session signing key; default derived from BOT_INTERNAL_KEY
    )

    # Voice notes (Phase 3)
    transcription_api_key: SecretStr | None = None
    # Any OpenAI-compatible /audio/transcriptions endpoint (OpenAI, Groq, ...). [CLIENT DECISION]
    transcription_api_url: str = "https://api.openai.com/v1"
    transcription_model: str = "whisper-1"

    # Lily's real replies as style examples (RAG, app/examples). Without a key: no examples.
    # Defaults to the transcription key (one OpenAI account for both).
    embedding_api_key: SecretStr | None = None
    embedding_api_url: str = "https://api.openai.com/v1"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 512

    media_dir: Path = Path("./media")
    sentry_dsn: SecretStr | None = None

    http_timeout_seconds: float = Field(default=10.0, ge=1, le=30)

    @property
    def effective_migration_url(self) -> str:
        return self.migration_database_url or self.database_url

    @property
    def effective_listen_url(self) -> str:
        return self.listen_database_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
