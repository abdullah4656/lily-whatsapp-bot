"""Builds the `ai` turn handler: knowledge cache (catalog, zones, prices) + tools + model."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.orchestrator import AnthropicModel, ModelClient, Orchestrator
from app.ai.tools import ToolDeps
from app.catalog import Catalog, load_catalog
from app.clients.factory import Clients
from app.config import Settings
from app.domain.time import now_kuwait
from app.examples.index import ExampleIndex
from app.examples.store import (
    Embedder,
    ExampleStore,
    InMemoryExampleStore,
    PostgresExampleStore,
)
from app.media.library import MediaLibrary
from app.owner.bot_settings import (
    BotSettingsStore,
    InMemoryBotSettingsStore,
    PostgresBotSettingsStore,
)
from app.owner.rules import InMemoryRuleStore, PostgresRuleStore, RuleStore
from app.pricing.catalog import PriceBook
from app.pricing.delivery import DeliveryMatcher
from app.repositories.bot_holds import BotHoldStore, InMemoryBotHoldStore, PostgresBotHoldStore
from app.repositories.conversations import ConversationStore
from app.repositories.tool_logs import InMemoryToolLogStore, PostgresToolLogStore, ToolLogStore
from app.whatsapp.sender import Sender


class Knowledge:
    """Catalog + delivery zones (refreshed every hour) and the PriceBook (own 10-min cache)."""

    def __init__(
        self,
        load: Callable[[], Awaitable[Catalog]],
        clients: Clients,
        ttl_seconds: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load = load
        self._clients = clients
        self._ttl = ttl_seconds
        self._clock = clock
        self._value: tuple[Catalog, DeliveryMatcher, PriceBook] | None = None
        self._at = 0.0

    async def get(self) -> tuple[Catalog, DeliveryMatcher, PriceBook]:
        if self._value is None or self._clock() - self._at >= self._ttl:
            catalog = await self._load()
            zones = await self._clients.booking.get_delivery_zones()
            matcher = DeliveryMatcher(zones, catalog.area_aliases)
            self._value = (catalog, matcher, PriceBook(self._clients.shopify, catalog))
            self._at = self._clock()
        return self._value

    def invalidate(self) -> None:
        """Reload on next use (the owner changed a setting)."""
        self._value = None


@dataclass
class Parts:
    """What the AI and the owner side share: the catalog cache, holds, tool logs, tool deps."""

    knowledge: Knowledge
    holds: BotHoldStore
    tool_logs: ToolLogStore
    deps: Callable[[], Awaitable[ToolDeps]]
    # set later by the wiring (HoldJobs.nudge_holders); read at call time
    on_slot_contested: Callable[..., Awaitable[Any]] | None = None
    rules: RuleStore | None = None  # temporary owner rules
    bot_settings: BotSettingsStore | None = None  # owner-editable settings (draft/auto)
    examples: ExampleIndex | None = None  # Lily's real replies as style examples (RAG)


def build_parts(
    settings: Settings,
    clients: Clients,
    conversations: ConversationStore,
    media: MediaLibrary,
    session_factory: async_sessionmaker[AsyncSession] | None,
    clock: Callable[[], datetime] = now_kuwait,
    embedder: Embedder | None = None,
) -> Parts:
    """Fake clients → seed catalog + in-memory holds/logs; real → schema bot."""
    if settings.use_fake_clients or session_factory is None:
        bot_settings: BotSettingsStore = InMemoryBotSettingsStore()

        async def load() -> Catalog:
            catalog = Catalog.from_seed()
            catalog.settings.update(bot_settings.overrides)
            return catalog

        holds: BotHoldStore = InMemoryBotHoldStore()
        tool_logs: ToolLogStore = InMemoryToolLogStore()
        rules: RuleStore = InMemoryRuleStore()
        example_store: ExampleStore = InMemoryExampleStore()
    else:

        async def load() -> Catalog:
            async with session_factory() as s:
                return await load_catalog(s)

        holds = PostgresBotHoldStore(session_factory)
        tool_logs = PostgresToolLogStore(session_factory)
        rules = PostgresRuleStore(session_factory)
        bot_settings = PostgresBotSettingsStore(session_factory)
        example_store = PostgresExampleStore(session_factory)

    knowledge = Knowledge(load, clients)
    parts = Parts(knowledge, holds, tool_logs, deps=None, rules=rules,  # type: ignore[arg-type]
                  bot_settings=bot_settings,
                  examples=ExampleIndex(example_store, embedder))  # fmt: skip

    async def provide() -> ToolDeps:
        catalog, matcher, prices = await knowledge.get()
        return ToolDeps(catalog, prices, matcher, clients.booking, holds, conversations, media,
                        tool_logs, clock, parts.on_slot_contested, rules)  # fmt: skip

    parts.deps = provide
    return parts


def build_ai_handler(
    settings: Settings,
    parts: Parts,
    conversations: ConversationStore,
    sender: Sender,
    model: ModelClient | None = None,
) -> Orchestrator:
    if model is None:
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        if not key:
            raise RuntimeError("TURN_HANDLER=ai needs ANTHROPIC_API_KEY")
        model = AnthropicModel(key)
    return Orchestrator(model, parts.deps, conversations, sender, parts.tool_logs,
                        examples=parts.examples)  # fmt: skip
