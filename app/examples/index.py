"""Finds Lily's replies to the past messages most similar to the customer's new message.

A few hundred examples fit in memory: the search is a dot product over unit vectors (a few
milliseconds). The list is reloaded every few minutes so new examples (owner edits, a new chat
import) are used without a restart. Any failure returns no examples: the bot still answers.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from app.examples.store import Embedder, Example, ExampleStore
from app.logging import log

RELOAD_SECONDS = 300
MIN_SIMILARITY = 0.35  # below this a past message is not really about the same thing
MAX_EXAMPLES = 6


class ExampleIndex:
    def __init__(self, store: ExampleStore, embedder: Embedder | None,
                 clock: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.store, self.embedder, self.clock = store, embedder, clock
        self._examples: list[Example] | None = None
        self._loaded_at = 0.0

    @property
    def enabled(self) -> bool:
        return self.embedder is not None

    async def _all(self) -> list[Example]:
        if self._examples is None or self.clock() - self._loaded_at > RELOAD_SECONDS:
            self._examples = [e for e in await self.store.all() if e.embedding]
            self._loaded_at = self.clock()
        return self._examples

    def invalidate(self) -> None:
        self._examples = None

    async def similar(self, customer_texts: list[str], k: int = MAX_EXAMPLES) -> list[Example]:
        query = "\n".join(t for t in customer_texts if t).strip()
        if not self.enabled or not query:
            return []
        try:
            examples = await self._all()
            if not examples:
                return []
            [q] = await self.embedder.embed([query[-1000:]])
        except Exception as exc:  # noqa: BLE001 - examples help, they are never required
            log.warning("examples_search_failed", error=str(exc))
            return []
        scored = sorted(((sum(a * b for a, b in zip(q, e.embedding, strict=False)), e)
                         for e in examples), key=lambda x: -x[0])  # fmt: skip
        return [e for s, e in scored[:k] if s >= MIN_SIMILARITY]

    async def add(self, examples: list[Example]) -> int:
        """Embeds and stores new examples (owner edits, chat imports)."""
        if not self.enabled or not examples:
            return 0
        vectors = []
        for i in range(0, len(examples), 100):
            batch = examples[i : i + 100]
            vectors += await self.embedder.embed([e.customer_text for e in batch])
        added = await self.store.add([
            Example(e.customer_text, e.reply_text, e.source, v, e.id, e.created_at)
            for e, v in zip(examples, vectors, strict=True)
        ])  # fmt: skip
        self.invalidate()
        return added


def examples_context(examples: list[Example]) -> str:
    """The turn-context block the model sees."""
    if not examples:
        return ""
    pairs = "\n\n".join(f"Customer: {e.customer_text}\nLily: {e.reply_text}" for e in examples)
    return (
        "<how_lily_answered_similar_messages>\n"
        "Real past replies of Lily Service to similar messages. Copy their style: length, "
        "wording, tone. Do NOT copy facts, prices or dates from them: those come only from "
        "<knowledge>, live_prices_kwd and the tools (old replies can be out of date).\n\n"
        f"{pairs}\n</how_lily_answered_similar_messages>"
    )
