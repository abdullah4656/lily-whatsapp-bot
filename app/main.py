"""FastAPI entry point."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from sqlalchemy import text

from app import __version__
from app.clients.factory import build_clients
from app.config import Settings, get_settings
from app.db import make_engine, make_session_factory, ping
from app.inbox.auth import build_auth
from app.inbox.routes import router as inbox_router
from app.logging import configure_logging, log
from app.owner.routes import router as owner_router
from app.seed.data import SETTINGS
from app.whatsapp.webhook import router as whatsapp_router
from app.wiring import Services, build_services


async def _debounce_seconds(session_factory) -> float:
    try:
        async with session_factory() as s:
            value = await s.scalar(
                text("select value from bot.settings where key = 'debounce_seconds'")
            )
        return float(value) if value is not None else float(SETTINGS["debounce_seconds"])
    except Exception as exc:  # noqa: BLE001 - DB down at boot: use the default, health shows it
        log.warning("settings_unavailable", error=str(exc))
        return float(SETTINGS["debounce_seconds"])


def create_app(
    settings: Settings | None = None,
    services_factory: Callable[[Settings, object], Services] | None = None,
) -> FastAPI:
    """services_factory(settings, session_factory) lets tests inject in-memory services."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        engine = make_engine(settings)
        session_factory = make_session_factory(engine)
        app.state.settings = settings
        app.state.engine = engine
        if services_factory is not None:
            services = services_factory(settings, session_factory)
        else:
            services = build_services(
                settings,
                build_clients(settings, session_factory),
                session_factory,
                debounce_seconds=await _debounce_seconds(session_factory),
            )
        app.state.services = services
        log.info("startup", env=settings.app_env, fake_clients=settings.use_fake_clients,
                 turn_handler=settings.turn_handler)  # fmt: skip
        try:
            recovered = await services.ingest.recover()
            if recovered:
                log.info("recovered_turns", count=len(recovered))
        except Exception as exc:  # noqa: BLE001
            log.warning("recover_failed", error=str(exc))
        services.jobs.start()
        if services.listener is not None:
            services.listener.start()
        try:
            yield
        finally:
            await services.jobs.stop()
            if services.listener is not None:
                await services.listener.stop()
            await services.ingest.debouncer.close()
            if services.owner is not None:
                await services.owner.drain()
            await engine.dispose()

    app = FastAPI(title="lily-bot", version=__version__, lifespan=lifespan)
    app.include_router(whatsapp_router)
    app.include_router(owner_router)
    app.include_router(inbox_router)
    app.state.inbox_auth = build_auth(settings)
    app.state.settings = settings

    @app.get("/health")
    async def health(request: Request) -> dict:
        try:
            await ping(request.app.state.engine)
            database = "ok"
        except Exception as exc:  # noqa: BLE001 - health must never raise
            log.warning("health_db_failed", error=str(exc))
            database = "error"
        return {
            "status": "ok" if database == "ok" else "degraded",
            "version": __version__,
            "env": settings.app_env,
            "fake_clients": settings.use_fake_clients,
            "turn_handler": settings.turn_handler,
            "database": database,
        }

    return app


app = create_app()
