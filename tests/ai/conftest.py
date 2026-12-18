"""Phase 4 test harness: the real orchestrator + tools with a scripted model and in-memory stores."""

from __future__ import annotations

import itertools
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.ai.orchestrator import ModelConfig, ModelError, ModelReply, Orchestrator
from app.ai.tools import ToolDeps, ToolExecutor, TurnState
from app.catalog import Catalog
from app.clients.shopify import FakeShopifyClient
from app.clients.whatsapp import FakeWhatsAppClient
from app.domain.time import KUWAIT_TZ
from app.media.library import InMemoryMediaStore, MediaLibrary
from app.pricing.catalog import PriceBook
from app.pricing.delivery import DeliveryMatcher
from app.repositories.bot_holds import InMemoryBotHoldStore
from app.repositories.conversations import InMemoryConversationStore
from app.repositories.fake_booking import FakeBookingRepository
from app.repositories.tool_logs import InMemoryToolLogStore
from app.seed.data import MEDIA, fake_shopify_prices
from app.whatsapp.sender import Sender

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=KUWAIT_TZ)  # Friday
PHONE = "+96550000000"
_ids = itertools.count(1)

# A complete Dafwa booking (the evening of Sunday 20 Dec 2026), as the model would save it.
DAFWA_FIELDS = {
    "package": "stand_dafwa",
    "customer_name": "سلوى",
    "date": "2026-12-20",
    "slot": "evening",
    "preferred_time": "16:00",
    "area": "السالمية",
    "block": "5",
    "street": "12",
    "house": "7",
    "floor": "أرضي",
    "notes": "",
    "phrases": ["مبروك التخرج"],
}


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


# ----------------------------------------------------------------------------- the model
def text(t: str) -> dict[str, Any]:
    return {"type": "text", "text": t}


def tool(name: str, inp: dict | None = None) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": inp or {}}


Step = list[dict[str, Any]] | Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | Exception


class ScriptedModel:
    """Returns the scripted content blocks in order; records every request."""

    def __init__(self, steps: list[Step] | None = None) -> None:
        self.steps: list[Step] = list(steps or [])
        self.requests: list[dict[str, Any]] = []

    def add(self, *steps: Step) -> None:
        self.steps.extend(steps)

    async def create(self, config: ModelConfig, system, messages, tools, tool_choice=None):
        self.requests.append({
            "config": config, "system": system, "messages": json.loads(json.dumps(messages)),
            "tools": tools, "tool_choice": tool_choice,
        })  # fmt: skip
        if not self.steps:
            raise AssertionError("ScriptedModel ran out of steps")
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        content = step(messages) if callable(step) else step
        uses_tools = any(b["type"] == "tool_use" for b in content)
        return ModelReply(content, "tool_use" if uses_tools else "end_turn",
                          {"input_tokens": 10, "output_tokens": 5}, config.model)  # fmt: skip


def last_tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The JSON outputs in the last tool_result message."""
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m["content"], list):
            return [json.loads(b["content"]) for b in m["content"]]
    return []


def all_tool_results(messages: list[dict[str, Any]]) -> list[Any]:
    out = []
    for m in messages:
        if m["role"] == "user" and isinstance(m["content"], list):
            out += [json.loads(b["content"]) for b in m["content"]]
    return out


# --------------------------------------------------------------------------- the harness
@dataclass
class Harness:
    clock: Clock
    catalog: Catalog
    store: InMemoryConversationStore
    whatsapp: FakeWhatsAppClient
    booking: FakeBookingRepository
    holds: InMemoryBotHoldStore
    tool_logs: InMemoryToolLogStore
    media: MediaLibrary
    sender: Sender
    deps: ToolDeps
    model: ScriptedModel
    orch: Orchestrator
    sent_before: int = 0
    seq: itertools.count = field(default_factory=lambda: itertools.count(1))

    async def conversation(self):
        return await self.store.get_or_create(PHONE, "Salwa")

    async def customer(self, *texts: str, kind: str = "text", reply_to: str | None = None,
                       local_file: str | None = None):  # fmt: skip
        """The customer sends messages; then one debounced turn runs. reply_to / local_file:
        a WhatsApp reply quoting one of our messages / a picture the customer sent."""
        conv = await self.conversation()
        for t in texts:
            self.clock.now += timedelta(seconds=5)
            await self.store.add_message(conv.id, "in", kind, text=t,
                                         wa_message_id=f"wamid.in.{next(self.seq)}",
                                         created_at=self.clock.now, reply_to=reply_to,
                                         local_file=local_file)  # fmt: skip
            await self.store.touch(conv.id, customer_at=self.clock.now)
        self.clock.now += timedelta(seconds=1)
        return await self.orch.handle_turn(conv.id)

    def sent(self) -> list:
        return self.whatsapp.sent

    async def state(self) -> TurnState:
        conv = await self.conversation()
        return TurnState(conv, uuid.uuid4(), dict(conv.booking_draft), conv.stage,
                         conv.mode, conv.language)  # fmt: skip


def make_harness(tmp_path, bot_mode: str = "auto", steps: list[Step] | None = None,
                 zones=None) -> Harness:  # fmt: skip
    clock = Clock()
    catalog = Catalog.from_seed()
    catalog.settings["bot_mode"] = bot_mode
    for m in MEDIA:
        if "TODO" not in (m.get("note") or ""):
            (tmp_path / m["file_name"]).write_bytes(b"img")
    store = InMemoryConversationStore()
    whatsapp = FakeWhatsAppClient()
    booking = FakeBookingRepository(clock=clock, zones=zones)
    holds = InMemoryBotHoldStore()
    tool_logs = InMemoryToolLogStore()
    media = MediaLibrary(InMemoryMediaStore(), whatsapp, tmp_path, clock=clock)
    sender = Sender(whatsapp, store, media, clock=clock)
    matcher = DeliveryMatcher(booking.zones)
    prices = PriceBook(FakeShopifyClient(fake_shopify_prices()), catalog)
    deps = ToolDeps(catalog, prices, matcher, booking, holds, store, media, tool_logs, clock)

    async def provide() -> ToolDeps:
        return deps

    model = ScriptedModel(steps)
    orch = Orchestrator(model, provide, store, sender, tool_logs, clock=clock)
    return Harness(clock, catalog, store, whatsapp, booking, holds, tool_logs, media, sender,
                   deps, model, orch)  # fmt: skip


@pytest.fixture
def h(tmp_path) -> Harness:
    return make_harness(tmp_path)


@pytest.fixture
def executor(h) -> ToolExecutor:
    return ToolExecutor(h.deps)


__all__ = ["DAFWA_FIELDS", "Harness", "ModelError", "NOW", "PHONE", "ScriptedModel",
           "last_tool_results", "make_harness", "text", "tool"]  # fmt: skip
