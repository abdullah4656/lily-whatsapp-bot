"""Settings the owner may change from the Inbox (bot.settings), with an allow-list.

Only what is safe to flip without a developer: draft ⇄ automatic replies. Everything else in
bot.settings stays developer-only. After a change the AI's 1-hour settings cache is refreshed at
once, so the next reply already follows it.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

EDITABLE: dict[str, set[Any]] = {
    "bot_mode": {"draft", "auto"},
}


class BotSettingsStore(ABC):
    @abstractmethod
    async def set(self, key: str, value: Any) -> None: ...


class InMemoryBotSettingsStore(BotSettingsStore):
    """Fake clients: overrides applied on top of the seed settings at every catalog load."""

    def __init__(self) -> None:
        self.overrides: dict[str, Any] = {}

    async def set(self, key: str, value: Any) -> None:
        self.overrides[key] = value


class PostgresBotSettingsStore(BotSettingsStore):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def set(self, key: str, value: Any) -> None:
        async with self.sessions() as s, s.begin():
            await s.execute(text(
                "insert into bot.settings (key, value) values (:k, cast(:v as jsonb)) "
                "on conflict (key) do update set value = excluded.value, updated_at = now()"),
                {"k": key, "v": json.dumps(value)})  # fmt: skip
