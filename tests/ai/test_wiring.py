"""TURN_HANDLER=ai: webhook payload → ingest → debounce → orchestrator → draft (default mode)."""

import pytest

from app.ai.orchestrator import Orchestrator
from app.clients.factory import build_clients
from app.config import Settings
from app.media.library import InMemoryMediaStore
from app.repositories.conversations import InMemoryConversationStore
from app.whatsapp.payloads import parse_webhook
from app.wiring import build_services
from tests.whatsapp.conftest import load

from .conftest import ScriptedModel, text, tool


def ai_settings(tmp_path, key=None) -> Settings:
    return Settings(_env_file=None, turn_handler="ai", use_fake_clients=True, media_dir=tmp_path,
                    anthropic_api_key=key)  # fmt: skip


def services(settings, model=None):
    return build_services(
        settings, build_clients(settings, None), None, conversations=InMemoryConversationStore(),
        media_store=InMemoryMediaStore(), debounce_seconds=0.02, model=model,
    )  # fmt: skip


def test_ai_needs_a_key(tmp_path):
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        services(ai_settings(tmp_path))


def test_ai_with_a_key_builds_the_real_client(tmp_path):
    s = services(ai_settings(tmp_path, key="sk-test"))
    assert isinstance(s.ingest.turn_handler, Orchestrator)


async def test_webhook_to_ai_draft(tmp_path):
    (tmp_path / "general_prices.jpg").write_bytes(b"jpg")
    model = ScriptedModel([
        [tool("send_media", {"media_id": "general_prices"})],
        [text("أهلاً وسهلاً حياكم الله ✨ على أي باكج حابين ندزلكم التفاصيل؟")],
    ])  # fmt: skip
    s = services(ai_settings(tmp_path), model)
    await s.ingest.handle_batch(parse_webhook(load("two_messages")))
    await s.ingest.debouncer.drain()

    assert len(model.requests) == 2  # one turn for both messages
    assert model.requests[0]["messages"][0]["content"] == "أبي ضيافة موج\nيوم الخميس الياي العصر"
    conv = next(iter(s.conversations.conversations.values()))
    out = [m for m in await s.conversations.recent_messages(conv.id, 10) if m.direction == "out"]
    assert [(m.kind, m.is_draft) for m in out] == [("text", True), ("image", True)]
    assert s.clients.whatsapp.sent == []  # bot_mode defaults to draft: nothing reaches WhatsApp
