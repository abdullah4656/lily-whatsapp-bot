"""Orchestrator (spec §6, §14.7): one customer turn.

load conversation → stop in mode human → system prompt (cached) + examples (cached) → last N
messages → turn context (Kuwait now, draft, stage, mode, hold, owner requests) as a
mid-conversation system message → tool loop (max 8 calls) → guard (one retry) → missed
escalations → draft (bot_mode = draft) or send → images after the text.

On a model failure nothing is sent and a `technical` alert is raised.
All Anthropic-specific code lives in this file (AnthropicModel).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from app.ai.guard import GuardContext, check_reply
from app.ai.tools import (
    TOOLS,
    WEEKDAYS_EN,
    ToolDeps,
    ToolExecutor,
    TurnState,
    deferral_phrase,
)
from app.booking.draft import DraftService
from app.clients.whatsapp import OutsideWindowError
from app.domain.enums import ConversationMode, EscalationReason
from app.domain.time import KUWAIT_TZ, now_kuwait
from app.logging import log
from app.media.library import MediaMissingError
from app.owner.rules import ActiveRules
from app.repositories.conversations import Conversation, ConversationStore, StoredMessage
from app.repositories.tool_logs import ToolLog, ToolLogStore
from app.whatsapp.sender import Sender

PROMPT_DIR = Path(__file__).parent / "prompt"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def load_system() -> list[dict[str, Any]]:
    """Stable system blocks: prompt + examples, cached together."""
    prompt = (PROMPT_DIR / "lily_system.md").read_text(encoding="utf-8")
    examples = (PROMPT_DIR / "examples.md").read_text(encoding="utf-8")
    return [
        {"type": "text", "text": prompt},
        {"type": "text", "text": examples, "cache_control": {"type": "ephemeral"}},
    ]


# --------------------------------------------------------------------------------- model
@dataclass(frozen=True)
class ModelReply:
    content: list[dict[str, Any]]  # API content blocks, sent back unchanged in the tool loop
    stop_reason: str | None
    usage: dict[str, Any] = field(default_factory=dict)
    model: str | None = None

    @property
    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text").strip()

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]


@dataclass(frozen=True)
class ModelConfig:
    model: str
    effort: str = "low"
    max_tokens: int = 16000


class ModelError(RuntimeError):
    pass


class ModelClient(Protocol):
    async def create(
        self,
        config: ModelConfig,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: dict[str, Any] | None = None,
    ) -> ModelReply: ...


class AnthropicModel:
    """Claude through the official SDK. Adaptive thinking (the model default), effort from
    settings, prompt caching, server-side refusal fallback; the SDK retries with backoff."""

    def __init__(self, api_key: str, timeout: float = 60.0, max_retries: int = 2,
                 fallbacks: bool = True) -> None:  # fmt: skip
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout, max_retries=max_retries
        )
        self._fallbacks = fallbacks

    async def create(self, config, system, messages, tools, tool_choice=None) -> ModelReply:
        kwargs: dict[str, Any] = {
            "model": config.model,
            "max_tokens": config.max_tokens,
            "system": system,
            "messages": messages,
            "tools": tools,
            "output_config": {"effort": config.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        try:
            if self._fallbacks:
                resp = await self._client.beta.messages.create(
                    betas=[FALLBACK_BETA], fallbacks="default", **kwargs
                )
            else:
                resp = await self._client.messages.create(**kwargs)
        except self._anthropic.APIError as exc:
            raise ModelError(f"anthropic: {type(exc).__name__}: {exc}") from exc
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise ModelError(f"refusal: {getattr(details, 'category', None)}")
        usage = resp.usage.model_dump(exclude_none=True) if resp.usage else {}
        usage["request_id"] = getattr(resp, "_request_id", None)
        return ModelReply(
            content=[b.model_dump(exclude_none=True) for b in resp.content],
            stop_reason=resp.stop_reason,
            usage=usage,
            model=resp.model,
        )

    async def aclose(self) -> None:
        await self._client.close()


# ------------------------------------------------------------------------------- history
_LATIN = re.compile(r"[A-Za-z]")
# links, e-mails and handles say nothing about the customer's language
_NOT_LANGUAGE = re.compile(r"(https?://|www\.)\S+|\S+@\S+|\b[\w-]+(\.[\w-]+)+(/\S*)?|@\w+")
_ARABIC = re.compile(r"[؀-ۿ]")


def detect_language(texts: list[str], current: str) -> str:
    """Arabic whenever the customer writes some Arabic (Kuwaitis mix in English product names);
    English only for Latin-only text; emoji / very short text keeps the current language."""
    joined = _NOT_LANGUAGE.sub(" ", " ".join(texts))
    if len(_ARABIC.findall(joined)) >= 3:
        return "ar"
    if len(_LATIN.findall(joined)) >= 3:
        return "en"
    return current


def _inbound_text(m: StoredMessage) -> str:
    if m.kind == "audio":
        return f"[voice note] {m.text}" if m.text else "[voice note that could not be transcribed]"
    if m.kind in ("image", "document", "video"):
        return f"[{m.kind}] {m.text}" if m.text else f"[{m.kind}]"
    if m.kind == "location":
        return f"[location] {m.text or ''}".strip()
    if m.text:
        return m.text
    return f"[{m.kind}]"


def _outbound_text(m: StoredMessage) -> str | None:
    if m.kind == "image":
        return f"[image sent: {m.media_id}]"
    if m.kind == "template":
        return f"[template message] {m.text or ''}".strip()
    return m.text


UNSENT_DRAFT = "[unsent draft: the customer has NOT received this] "


def history_to_messages(history: list[StoredMessage]) -> list[dict[str, Any]]:
    """Stored messages → alternating user/assistant text messages. Drafts the owner has not
    sent are kept (so the bot does not contradict them) but marked: the customer never saw them,
    so the bot must not say "the prices reached you above"."""
    out: list[dict[str, Any]] = []
    for m in history:
        if m.kind == "system":
            continue
        role = "user" if m.direction == "in" else "assistant"
        text = _inbound_text(m) if role == "user" else _outbound_text(m)
        if not text:
            continue
        if role == "assistant" and m.is_draft:
            text = UNSENT_DRAFT + text
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


# ------------------------------------------------------------------------------- outcome
@dataclass
class TurnOutcome:
    conversation_id: UUID
    text: str | None = None
    media: list[str] = field(default_factory=list)
    drafted: bool = False
    escalations: list[str] = field(default_factory=list)
    guard_problems: list[list[str]] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    error: str | None = None


DepsProvider = Callable[[], Awaitable[ToolDeps]]


class Orchestrator:
    """The `ai` turn handler (TURN_HANDLER=ai)."""

    def __init__(
        self,
        model: ModelClient,
        deps: DepsProvider,
        conversations: ConversationStore,
        sender: Sender,
        tool_logs: ToolLogStore,
        clock: Callable[[], datetime] = now_kuwait,
        system: list[dict[str, Any]] | None = None,
    ) -> None:
        self.model = model
        self.deps = deps
        self.store = conversations
        self.sender = sender
        self.tool_logs = tool_logs
        self.clock = clock
        self.system = system or load_system()

    async def __call__(self, conversation: Conversation, messages: list[StoredMessage]) -> None:
        await self.handle_turn(conversation.id)

    # ----------------------------------------------------------------------- the turn
    async def handle_turn(
        self, conversation_id: UUID, owner_update: str | None = None
    ) -> TurnOutcome | None:
        """One turn. With owner_update (the owner answered an alert / handed back): the bot writes
        the next message to the customer even though the customer wrote nothing new."""
        conv = await self.store.get(conversation_id)
        if conv is None or conv.mode == ConversationMode.HUMAN:
            return None
        deps = await self.deps()
        rules = await self._active_rules(deps)
        if rules.bot_paused:
            log.info("bot_paused_no_reply", conversation_id=str(conv.id))
            return None  # owner rule: every chat waits for the owner
        settings = deps.catalog.settings
        history = await self.store.recent_messages(
            conv.id, int(settings.get("history_messages", 25))
        )
        if owner_update is None and (not history or history[-1].direction != "in"):
            return None  # already answered (e.g. a draft is waiting for the owner)

        new_in = [m.text for m in history[_last_out(history) + 1 :] if m.text]
        language = detect_language(new_in, conv.language)
        if language != conv.language:
            await self.store.set_fields(conv.id, language=language)

        alerts = await self.store.alerts_for(conv.id)
        state = TurnState(
            conversation=conv, turn_id=uuid.uuid4(), draft=dict(conv.booking_draft or {}),
            stage=conv.stage, mode=conv.mode, language=language,
            escalated={a.reason for a in alerts if a.status == "open"}, rules=rules,
        )  # fmt: skip
        outcome = TurnOutcome(conv.id)
        executor = ToolExecutor(deps)
        try:
            context = await self._turn_context(state, deps, alerts)
            msgs = history_to_messages(history)
            if owner_update is not None:
                msgs.append({"role": "user", "content": TEAM_UPDATE.format(update=owner_update)})
            msgs.append({"role": "system", "content": context})
            text = await self._run_with_guard(state, executor, deps, msgs, outcome)
            await self._missed_escalations(state, executor, outcome)
        except Exception as exc:  # noqa: BLE001 - never crash the webhook pipeline
            log.exception("turn_failed", conversation_id=str(conv.id), error=str(exc))
            outcome.error = str(exc)
            await self._technical(state, executor, f"model/turn failure: {exc}")
            return outcome

        if text:
            await self._deliver(state, settings, text, outcome)
        return outcome

    async def _run_with_guard(self, state, executor, deps, msgs, outcome) -> str | None:
        prior = await self.tool_logs.outputs_for(state.conversation.id)
        active = await deps.holds.active_for_conversation(state.conversation.id)
        for attempt in range(2):
            text = await self._tool_loop(state, executor, deps, msgs, outcome)
            result = check_reply(text, GuardContext(
                conversation_outputs=prior, turn_outputs=state.outputs,
                availability=state.availability, quote_text=state.quote_text,
                held_this_turn=state.held, has_active_hold=bool(active),
                stage=state.stage, waiting_at_start=state.started_mode == "waiting_owner",
            ))  # fmt: skip
            if result.ok:
                return text
            outcome.guard_problems.append(result.problems)
            log.warning("guard_failed", attempt=attempt + 1, problems=result.problems,
                        conversation_id=str(state.conversation.id))  # fmt: skip
            if attempt == 0:
                if msgs and msgs[-1]["role"] == "assistant":
                    msgs.pop()  # the rejected reply is not part of the conversation
                feedback = (
                    "Your reply was NOT sent, because: "
                    + " | ".join(result.problems)
                    + "\nWrite the reply to the customer again, fixing these points."
                )
                if msgs[-1]["role"] == "system":
                    msgs[-1] = {
                        "role": "system",
                        "content": msgs[-1]["content"] + "\n\n" + feedback,
                    }
                else:
                    msgs.append({"role": "system", "content": feedback})
        # Second failure: the owner takes it from here.
        await self._technical(state, executor, "guard rejected the reply twice: "
                              + "; ".join(outcome.guard_problems[-1]))  # fmt: skip
        if state.started_mode == "waiting_owner":
            return None  # the customer already heard the deferral phrase
        return deferral_phrase(EscalationReason.TECHNICAL, state.language)

    async def _tool_loop(self, state, executor, deps, msgs, outcome) -> str:
        settings = deps.catalog.settings
        config = ModelConfig(
            model=str(settings.get("model_main", "claude-sonnet-5-5")),
            effort=str(settings.get("model_effort", "low")),
        )
        max_calls = int(settings.get("max_tool_calls_per_turn", 8))
        calls = 0
        tool_choice = None
        for _ in range(max_calls + 2):
            started = time.perf_counter()
            reply = await self.model.create(config, self.system, msgs, TOOLS, tool_choice)
            await self._log_model(state, reply, started)
            msgs.append({"role": "assistant", "content": reply.content})
            if not reply.tool_uses:
                return reply.text
            results = []
            for tu in reply.tool_uses:
                calls += 1
                outcome.tool_calls.append(tu["name"])
                if calls > max_calls:
                    output, is_error = (
                        {"error": "tool_limit_reached: reply to the customer now"},
                        True,
                    )
                else:
                    output, is_error = await executor.execute(state, tu["name"], tu.get("input"))
                results.append({
                    "type": "tool_result", "tool_use_id": tu["id"],
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                    **({"is_error": True} if is_error else {}),
                })  # fmt: skip
            msgs.append({"role": "user", "content": results})
            if calls >= max_calls:
                tool_choice = {"type": "none"}
        return ""

    async def _missed_escalations(self, state, executor, outcome) -> None:
        """A tool said 'escalate' but the model did not: raise it anyway (safety net)."""
        for reason, tool in list(state.pending_escalations.items()):
            if reason in state.escalated:
                continue
            try:
                r = EscalationReason(reason)
            except ValueError:
                continue
            log.warning("auto_escalation", reason=reason, tool=tool,
                        conversation_id=str(state.conversation.id))  # fmt: skip
            await executor.escalate(state, r, f"(تلقائي) {reason} من {tool}")
        outcome.escalations = sorted(state.escalated)

    async def _technical(self, state: TurnState, executor: ToolExecutor, summary: str) -> None:
        try:
            await executor.escalate(state, EscalationReason.TECHNICAL, summary[:500])
        except Exception as exc:  # noqa: BLE001
            log.exception("technical_alert_failed", error=str(exc))

    async def _deliver(self, state, settings, text, outcome) -> None:
        draft = str(settings.get("bot_mode", "draft")) != "auto"
        conv_id = state.conversation.id
        try:
            await self.sender.send_text(conv_id, text, draft=draft)
        except OutsideWindowError:
            log.error("reply_outside_window", conversation_id=str(conv_id))
            return
        outcome.text, outcome.drafted = text, draft
        for media_id in state.queued_media:
            try:
                await self.sender.send_media(conv_id, media_id, draft=draft)
                outcome.media.append(media_id)
            except (MediaMissingError, OutsideWindowError) as exc:
                log.warning("media_not_sent", media_id=media_id, error=str(exc))

    async def _log_model(self, state: TurnState, reply: ModelReply, started: float) -> None:
        try:
            await self.tool_logs.add(ToolLog(
                state.conversation.id, state.turn_id, "model", None,
                {"stop_reason": reply.stop_reason, "model": reply.model},
                int((time.perf_counter() - started) * 1000), reply.usage,
            ))  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            log.warning("model_log_failed", error=str(exc))

    async def _active_rules(self, deps: ToolDeps) -> ActiveRules:
        if deps.rules is None:
            return ActiveRules()
        try:
            now = self.clock()
            return ActiveRules.from_rules(await deps.rules.active(now), now)
        except Exception as exc:  # noqa: BLE001 - a rules read failure must not stop the bot
            log.warning("owner_rules_read_failed", error=str(exc))
            return ActiveRules()

    # -------------------------------------------------------------------- turn context
    async def _turn_context(self, state: TurnState, deps: ToolDeps, alerts) -> str:
        now = self.clock().astimezone(KUWAIT_TZ)
        conv = state.conversation
        missing = DraftService(deps.catalog, deps.matcher, clock=self.clock).missing(state.draft)
        holds = await deps.holds.active_for_conversation(conv.id)
        lines = [
            "<turn_context>",
            f"now: {now:%Y-%m-%d %H:%M} {WEEKDAYS_EN[now.weekday()]} (Asia/Kuwait)",
            f"customer: {conv.customer_name or 'unknown name'}, WhatsApp {conv.phone}",
            f"reply_language: {'English' if state.language == 'en' else 'Kuwaiti Arabic'}",
            f"stage: {state.stage}",
            "booking_draft: " + json.dumps(
                {k: v for k, v in state.draft.items() if k != "quote"}, ensure_ascii=False
            ),
            "missing_fields: " + (", ".join(missing) if missing else "none"),
        ]  # fmt: skip
        gift = state.draft.get("gift_from")
        if conv.role == "gift_recipient" and isinstance(gift, dict):
            lines.append(GIFT_RECIPIENT.format(
                sender=gift.get("sender_name", "?"), package=state.draft.get("package", "?"),
                collect=GIFT_COLLECT.get(gift.get("gift_case"), GIFT_COLLECT[3]),
            ))  # fmt: skip
        elif conv.role == "gift_recipient":
            lines.append("role: this person is the RECIPIENT of a gift (see the owner's notes).")
        for h in holds:
            lines.append(
                f"active_hold: {h.hold_type.value} hold on {h.booking_date} {h.slot.value}, "
                f"expires {h.expires_at.astimezone(KUWAIT_TZ):%H:%M}"
            )
        open_alerts = [a for a in alerts if a.status == "open"]
        if state.mode == ConversationMode.WAITING_OWNER:
            lines.append(
                "mode: WAITING FOR THE OWNER. The customer has already been told you are checking "
                "with the team. Do not repeat that phrase. Answer only general questions (package "
                "contents, policies, delivery windows, images) and promise nothing about the "
                "pending request. check_availability, hold_slot, build_quote and "
                "submit_for_payment are not available."
            )
        for a in open_alerts:
            lines.append(f"waiting_on_owner: {a.reason} — {a.summary}")
        for a in alerts:
            if a.status != "open" and a.owner_note:
                lines.append(f"owner_note ({a.reason}, {a.status}): {a.owner_note}")
        lines.append("</turn_context>")
        names = {k: p.name_ar for k, p in deps.catalog.packages.items()}
        temporary = state.rules.context(names, KUWAIT_TZ)
        if temporary:
            lines.append(temporary)
        return "\n".join(lines)


TEAM_UPDATE = (
    "<team_update>{update}</team_update>\n"
    "(This note is from the Lily Service team, not from the customer; the customer has not written "
    "anything new. Write the next message to the customer based on it, in the customer's "
    "language, without quoting the note.)"
)
GIFT_RECIPIENT = (
    "role: GIFT RECIPIENT. {sender} sent them {package} as a gift; the sender pays, so never "
    "discuss prices, the bill or payment with this person. Collect only: {collect}. Save what they "
    "give with save_booking_details. When you have it, escalate gift_order with a summary that "
    'starts with "تفاصيل المستلمة".'
)
GIFT_COLLECT = {
    1: "the delivery address and the best arrival time (date and package are already set)",
    2: "the preferred time and the delivery address",
    3: "the date and slot they prefer (check availability), their package choices, the "
    "preferred time and the delivery address",
}


def _last_out(history: list[StoredMessage]) -> int:
    return max((i for i, m in enumerate(history) if m.direction == "out"), default=-1)
