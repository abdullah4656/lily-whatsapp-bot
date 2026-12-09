"""AnthropicModel request shape and response conversion, with the SDK call stubbed (no network)."""

import pytest
from anthropic.types.beta import BetaMessage

from app.ai.orchestrator import FALLBACK_BETA, AnthropicModel, ModelConfig, ModelError, load_system
from app.ai.tools import TOOLS


def message(content, stop_reason="end_turn", **extra) -> BetaMessage:
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 50, "output_tokens": 7, "cache_read_input_tokens": 40},
        **extra,
    })  # fmt: skip


@pytest.fixture
def model(monkeypatch):
    m = AnthropicModel("sk-test")
    m.calls = []

    async def create(**kwargs):
        m.calls.append(kwargs)
        return m.next

    monkeypatch.setattr(m._client.beta.messages, "create", create)
    return m


async def test_request_shape(model):
    model.next = message([
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "tool_use", "id": "toolu_1", "name": "get_current_datetime", "input": {}},
    ], "tool_use")  # fmt: skip
    system = load_system()
    msgs = [{"role": "user", "content": "هلا"}, {"role": "system", "content": "<turn_context/>"}]
    reply = await model.create(ModelConfig("claude-sonnet-5-5", "low"), system, msgs, TOOLS)

    [kw] = model.calls
    assert kw["model"] == "claude-sonnet-5-5" and kw["max_tokens"] == 16000
    assert kw["output_config"] == {"effort": "low"}
    assert "thinking" not in kw  # adaptive thinking is the model default
    assert "temperature" not in kw and "tool_choice" not in kw
    assert kw["cache_control"] == {"type": "ephemeral"}
    assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert kw["system"] is system and kw["tools"] is TOOLS and kw["messages"] is msgs

    # thinking blocks are kept so they can be sent back unchanged within the tool loop
    assert reply.content[0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert reply.tool_uses[0]["name"] == "get_current_datetime"
    assert reply.usage["cache_read_input_tokens"] == 40


async def test_text_and_tool_choice(model):
    model.next = message([{"type": "text", "text": "أهلاً"}, {"type": "text", "text": "💜"}])
    reply = await model.create(ModelConfig("m"), [], [], TOOLS, {"type": "none"})
    assert model.calls[0]["tool_choice"] == {"type": "none"}
    assert reply.text == "أهلاً\n💜" and reply.tool_uses == []


async def test_refusal_is_an_error(model):
    model.next = message([], "refusal")
    with pytest.raises(ModelError, match="refusal"):
        await model.create(ModelConfig("m"), [], [], TOOLS)


async def test_api_errors_become_model_errors(monkeypatch):
    import anthropic
    import httpx

    m = AnthropicModel("sk-test")

    async def boom(**kwargs):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))

    monkeypatch.setattr(m._client.beta.messages, "create", boom)
    with pytest.raises(ModelError, match="APIConnectionError"):
        await m.create(ModelConfig("m"), [], [], TOOLS)
