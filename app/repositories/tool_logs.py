"""bot.tool_logs: every tool call and every model call (spec §5, §10 usage summary)."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True)
class ToolLog:
    conversation_id: UUID | None
    turn_id: UUID | None
    tool: str  # a tool name, or "model" for one model request (tokens filled)
    input: Any = None
    output: Any = None
    duration_ms: int | None = None
    tokens: dict[str, Any] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class ToolLogStore(ABC):
    @abstractmethod
    async def add(self, entry: ToolLog) -> None: ...

    @abstractmethod
    async def outputs_for(self, conversation_id: UUID, limit: int = 200) -> list[Any]:
        """Outputs of tool calls (not model calls) in this conversation, oldest first."""

    @abstractmethod
    async def recent_for(self, conversation_id: UUID, limit: int = 100) -> list[ToolLog]:
        """Tool and model calls of this conversation, oldest first (AI Inbox)."""

    @abstractmethod
    async def model_usage(
        self, since: datetime
    ) -> list[tuple[str | None, dict[str, Any], UUID | None]]:
        """(model, usage, turn_id) of every model request since `since` (Inbox cost figures)."""


class InMemoryToolLogStore(ToolLogStore):
    def __init__(self) -> None:
        self.entries: list[ToolLog] = []

    async def add(self, entry: ToolLog) -> None:
        self.entries.append(entry)

    async def outputs_for(self, conversation_id: UUID, limit: int = 200) -> list[Any]:
        rows = [
            e.output
            for e in self.entries
            if e.conversation_id == conversation_id and e.tool != "model"
        ]
        return rows[-limit:]

    async def recent_for(self, conversation_id: UUID, limit: int = 100) -> list[ToolLog]:
        return [e for e in self.entries if e.conversation_id == conversation_id][-limit:]

    async def model_usage(
        self, since: datetime
    ) -> list[tuple[str | None, dict[str, Any], UUID | None]]:
        return [((e.output or {}).get("model"), e.tokens or {}, e.turn_id) for e in self.entries
                if e.tool == "model" and e.created_at >= since]  # fmt: skip


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


class PostgresToolLogStore(ToolLogStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def add(self, entry: ToolLog) -> None:
        sql = text(
            "insert into bot.tool_logs (conversation_id, turn_id, tool, input, output, duration_ms, tokens) "
            "values (:c, :t, :n, cast(:i as jsonb), cast(:o as jsonb), :d, cast(:k as jsonb))"
        )
        async with self._sessions() as s, s.begin():
            await s.execute(sql, {
                "c": entry.conversation_id, "t": entry.turn_id, "n": entry.tool,
                "i": _json(entry.input), "o": _json(entry.output), "d": entry.duration_ms,
                "k": _json(entry.tokens),
            })  # fmt: skip

    async def outputs_for(self, conversation_id: UUID, limit: int = 200) -> list[Any]:
        sql = text(
            "select output from (select output, id from bot.tool_logs where conversation_id = :c "
            "and tool <> 'model' order by id desc limit :l) x order by id"
        )
        async with self._sessions() as s:
            return [r[0] for r in (await s.execute(sql, {"c": conversation_id, "l": limit})).all()]

    async def recent_for(self, conversation_id: UUID, limit: int = 100) -> list[ToolLog]:
        sql = text(
            "select conversation_id, turn_id, tool, input, output, duration_ms, tokens, created_at "
            "from (select *, id as seq from bot.tool_logs where conversation_id = :c "
            "order by id desc limit :l) x order by seq"
        )
        async with self._sessions() as s:
            rows = (await s.execute(sql, {"c": conversation_id, "l": limit})).all()
        return [ToolLog(**dict(r._mapping)) for r in rows]

    async def model_usage(
        self, since: datetime
    ) -> list[tuple[str | None, dict[str, Any], UUID | None]]:
        sql = text(
            "select output->>'model' as model, tokens, turn_id from bot.tool_logs "
            "where tool = 'model' and created_at >= :since"
        )
        async with self._sessions() as s:
            rows = (await s.execute(sql, {"since": since})).all()
        return [(r.model, r.tokens or {}, r.turn_id) for r in rows]
