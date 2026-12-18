"""Storage of reply examples and the embedding client."""

from __future__ import annotations

import hashlib
import math
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text as _sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True)
class Example:
    customer_text: str
    reply_text: str
    source: str  # chat_export | owner_edit
    embedding: list[float] = field(default_factory=list, repr=False)
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


# ------------------------------------------------------------------------------ embeddings
class Embedder(ABC):
    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """One unit-length vector per text (cosine similarity = dot product)."""


def normalise(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class OpenAIEmbedder(Embedder):
    """Any OpenAI-compatible /embeddings endpoint (OpenAI; Voyage AI answers the same shape)."""

    def __init__(self, api_key: str, base_url: str = "https://api.openai.com/v1",
                 model: str = "text-embedding-3-small", dimensions: int | None = 512,
                 timeout: float = 10.0) -> None:  # fmt: skip
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}"},
        )  # fmt: skip
        self.model, self.dimensions = model, dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        body: dict[str, Any] = {"model": self.model, "input": texts}
        if self.dimensions:
            body["dimensions"] = self.dimensions
        r = await self._client.post("/embeddings", json=body)
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        return [normalise(d["embedding"]) for d in data]

    async def aclose(self) -> None:
        await self._client.aclose()


class FakeEmbedder(Embedder):
    """Tests: bag of words hashed into 64 dimensions, so shared words mean similar texts."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * 64
            for w in t.split():
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1.0
            out.append(normalise(v))
        return out


# --------------------------------------------------------------------------------- stores
class ExampleStore(ABC):
    @abstractmethod
    async def add(self, examples: list[Example]) -> int: ...

    @abstractmethod
    async def all(self) -> list[Example]: ...


class InMemoryExampleStore(ExampleStore):
    def __init__(self) -> None:
        self.examples: list[Example] = []

    async def add(self, examples: list[Example]) -> int:
        known = {(e.customer_text, e.reply_text) for e in self.examples}
        new = [e for e in examples if (e.customer_text, e.reply_text) not in known]
        self.examples += new
        return len(new)

    async def all(self) -> list[Example]:
        return list(self.examples)


class PostgresExampleStore(ExampleStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def add(self, examples: list[Example]) -> int:
        if not examples:
            return 0
        sql = _sql(
            "insert into bot.reply_examples (id, customer_text, reply_text, source, embedding) "
            "values (:i, :c, :r, :s, :e) on conflict (customer_text, reply_text) do nothing"
        )
        added = 0
        async with self._sessions() as s, s.begin():
            for e in examples:
                res = await s.execute(sql, {"i": e.id, "c": e.customer_text, "r": e.reply_text,
                                            "s": e.source, "e": e.embedding})  # fmt: skip
                added += res.rowcount or 0
        return added

    async def all(self) -> list[Example]:
        async with self._sessions() as s:
            rows = (await s.execute(_sql(
                "select id, customer_text, reply_text, source, embedding, created_at "
                "from bot.reply_examples where active"))).all()  # fmt: skip
        return [Example(r.customer_text, r.reply_text, r.source, list(r.embedding or []),
                        r.id, r.created_at) for r in rows]  # fmt: skip
