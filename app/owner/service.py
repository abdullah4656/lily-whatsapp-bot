"""Owner actions behind the AI Inbox (spec §9, §14.7, §14.8).

Each method is one button in the Inbox. Errors the owner can act on are OwnerError(status, msg).
After the owner answers a BLOCKING alert (approve / reject) the conversation goes back to the
bot (unless other blocking alerts are still open) and the bot writes the next message to the
customer with the owner's answer (a "team update" turn, in the background).
"""

from __future__ import annotations

import asyncio
import statistics
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from app.ai.cost import call_cost
from app.ai.tools import ToolDeps
from app.booking.holds import HoldService
from app.clients.whatsapp import OutsideWindowError, WhatsAppError
from app.domain.enums import ConversationMode, EscalationReason, HoldType, Slot
from app.domain.time import KUWAIT_TZ
from app.examples.index import ExampleIndex
from app.examples.store import Example
from app.logging import log
from app.owner.bot_settings import EDITABLE, BotSettingsStore
from app.owner.notify import CustomerNotifier
from app.owner.rules import Rule, RuleError, RuleKind, validate
from app.owner.texts import DEEMA_RECEIVED, PAYMENT_LINK, lang
from app.repositories.conversations import (
    Alert,
    Conversation,
    ConversationStore,
    StoredMessage,
)
from app.repositories.tool_logs import ToolLogStore
from app.whatsapp.sender import Sender

DepsProvider = Callable[[], Awaitable[ToolDeps]]
FollowUp = Callable[[UUID, str], Awaitable[Any]]


class OwnerError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _now() -> datetime:
    return datetime.now(UTC)


class OwnerService:
    def __init__(
        self,
        store: ConversationStore,
        sender: Sender,
        customers: CustomerNotifier,
        deps: DepsProvider,
        tool_logs: ToolLogStore,
        followup: FollowUp | None = None,
        clock: Callable[[], datetime] = _now,
        spawn: Callable[[Coroutine[Any, Any, Any]], Any] | None = None,
    ) -> None:
        self.store = store
        self.sender = sender
        self.customers = customers
        self.deps = deps
        self.tool_logs = tool_logs
        self.followup = followup
        self.clock = clock
        self._tasks: set[asyncio.Task] = set()
        self._spawn = spawn or self._background
        # set by the wiring (Inbox features); None in tests that do not need them
        self.bot_settings: BotSettingsStore | None = None
        self.refresh_knowledge: Callable[[], None] | None = None
        self.media_dir: Path | None = None
        self.examples: ExampleIndex | None = None  # drafts she edits become style examples

    # ------------------------------------------------------------------------ helpers
    def _background(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for background follow-up turns (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _conv(self, conversation_id: UUID) -> Conversation:
        conv = await self.store.get(conversation_id)
        if conv is None:
            raise OwnerError(404, "conversation not found")
        return conv

    async def _open_alert(self, alert_id: UUID) -> Alert:
        alert = await self.store.get_alert(alert_id)
        if alert is None:
            raise OwnerError(404, "alert not found")
        if alert.status != "open":
            raise OwnerError(409, f"alert is already {alert.status}")
        return alert

    async def _run_followup(self, conversation_id: UUID, update: str) -> Any:
        if self.followup is None:
            return None
        try:
            return await self.followup(conversation_id, update)
        except Exception as exc:  # noqa: BLE001 - the owner action itself already succeeded
            log.exception("owner_followup_failed", conversation_id=str(conversation_id),
                          error=str(exc))  # fmt: skip

    async def _back_to_bot(self, conv: Conversation) -> bool:
        """waiting_owner → bot when no blocking alert is left open. Never leaves human mode."""
        if conv.mode != ConversationMode.WAITING_OWNER:
            return conv.mode == ConversationMode.BOT
        still = [a for a in await self.store.alerts_for(conv.id, 50)
                 if a.status == "open" and a.blocking]  # fmt: skip
        if still:
            return False
        await self.store.set_fields(conv.id, mode=ConversationMode.BOT.value)
        return True

    # ------------------------------------------------------------------------ reads
    async def alerts(self, status: str | None = "open") -> list[dict[str, Any]]:
        alerts = await self.store.list_alerts(status)
        convs = await self.store.get_many([a.conversation_id for a in alerts])
        out = []
        for a in alerts:
            conv = convs.get(a.conversation_id)
            out.append({**asdict(a), "customer_name": conv and conv.customer_name,
                        "phone": conv and conv.phone, "mode": conv and conv.mode})  # fmt: skip
        return out

    async def conversations(self, mode: str | None = None, limit: int = 50) -> list[dict]:
        draft_rows, alert_rows, conv_rows = await asyncio.gather(
            self.store.list_drafts(1000), self.store.list_alerts("open", 1000),
            self.store.list_conversations(limit, mode))  # fmt: skip
        drafts: dict[UUID, int] = {}
        for m in draft_rows:
            drafts[m.conversation_id] = drafts.get(m.conversation_id, 0) + 1
        open_alerts: dict[UUID, int] = {}
        for a in alert_rows:
            open_alerts[a.conversation_id] = open_alerts.get(a.conversation_id, 0) + 1
        return [
            {**asdict(c), "open_alerts": open_alerts.get(c.id, 0), "drafts": drafts.get(c.id, 0)}
            for c in conv_rows
        ]

    async def conversation(self, conversation_id: UUID) -> dict[str, Any]:
        conv = await self._conv(conversation_id)
        d = await self.deps()
        messages, alerts, holds, tool_log = await asyncio.gather(
            self.store.recent_messages(conv.id, 200), self.store.alerts_for(conv.id, 50),
            d.holds.active_for_conversation(conv.id), self.tool_logs.recent_for(conv.id, 100))  # fmt: skip
        return {
            "conversation": asdict(conv),
            "messages": [asdict(m) for m in messages],
            "alerts": [asdict(a) for a in alerts],
            "holds": [asdict(h) for h in holds],
            "tool_log": [asdict(t) for t in tool_log],
        }

    async def holds(self) -> list[dict[str, Any]]:
        """Active holds the bot made (dashboard), soonest expiry first."""
        d = await self.deps()
        out = []
        active = sorted(await d.holds.list_active(), key=lambda h: h.expires_at)
        convs = await self.store.get_many([h.conversation_id for h in active])
        for h in active:
            conv = convs.get(h.conversation_id)
            item = d.catalog.by_product_id(h.product_id)
            out.append({**asdict(h), "customer_name": conv and conv.customer_name,
                        "phone": conv and conv.phone,
                        "package": item.name_ar if item else h.product_id})  # fmt: skip
        return out

    async def drafts(self) -> list[dict[str, Any]]:
        return [asdict(m) for m in await self.store.list_drafts()]

    # ------------------------------------------------------------------------ alerts
    async def approve(self, alert_id: UUID, note: str | None, by: str) -> dict[str, Any]:
        alert = await self._open_alert(alert_id)
        conv = await self._conv(alert.conversation_id)
        result: dict[str, Any] = {"alert_id": str(alert_id), "status": "approved"}
        extra = ""
        if alert.reason == EscalationReason.PERIOD_FULL:
            result["hold"] = await self._override_hold(conv)
            extra = (" A temporary hold was made for the customer over the full period "
                     "(owner override); continue the booking.")  # fmt: skip
        elif alert.reason == EscalationReason.UNDER_24H:
            extra = (" Under 24 hours the system cannot hold the slot or take payment: collect and "
                     "save the remaining details and show the bill (build_quote), but do NOT call "
                     "hold_slot or submit_for_payment. Tell the customer the team will finish the "
                     "booking and send the payment link.")  # fmt: skip
        elif alert.reason == EscalationReason.GIFT_ORDER:
            result["gift"] = await self._start_gift(conv)
            case = (conv.booking_draft or {}).get("gift_case")
            extra = (" The gift recipient has been contacted with the approved message."
                     + (" Do NOT send the bill or payment to the sender until the team confirms "
                        "the recipient's date (gift case 3)." if case == 3 else
                        " Continue with the bill and payment with the sender."))  # fmt: skip
        await self._close(alert, "approved", note, by)
        result["mode"] = await self._after_answer(conv, alert, "APPROVED", note, extra)
        return result

    async def reject(self, alert_id: UUID, note: str | None, by: str) -> dict[str, Any]:
        alert = await self._open_alert(alert_id)
        conv = await self._conv(alert.conversation_id)
        await self._close(alert, "rejected", note, by)
        mode = await self._after_answer(conv, alert, "DECLINED", note, "")
        return {"alert_id": str(alert_id), "status": "rejected", "mode": mode}

    async def resolve(self, alert_id: UUID, note: str | None, by: str) -> dict[str, Any]:
        """Close without a bot message (e.g. a payment alert the owner has dealt with)."""
        alert = await self._open_alert(alert_id)
        conv = await self._conv(alert.conversation_id)
        await self._close(alert, "resolved", note, by)
        if alert.blocking:
            await self._back_to_bot(conv)
        return {"alert_id": str(alert_id), "status": "resolved"}

    async def _close(self, alert: Alert, status: str, note: str | None, by: str) -> None:
        await self.store.update_alert(alert.id, status=status, owner_note=note or None,
                                      resolved_by=by, resolved_at=self.clock())  # fmt: skip

    async def _after_answer(self, conv: Conversation, alert: Alert, verdict: str,
                            note: str | None, extra: str) -> str:  # fmt: skip
        if not alert.blocking:
            return conv.mode
        back = await self._back_to_bot(conv)
        if back:
            update = (f"The owner {verdict} the request ({alert.reason}: {alert.summary})."
                      + (f" Owner's note: {note}." if note else "") + extra)  # fmt: skip
            self._spawn(self._run_followup(conv.id, update))
        return (await self.store.get(conv.id)).mode

    async def _override_hold(self, conv: Conversation) -> dict[str, Any]:
        draft = conv.booking_draft or {}
        if not all(draft.get(k) for k in ("package", "date", "slot")):
            raise OwnerError(409, "the draft has no package/date/slot to hold")
        d = await self.deps()
        outcome = await HoldService(d.booking, d.holds, d.catalog, clock=d.clock).hold(
            conv.id, draft.get("phone") or conv.phone, draft["package"],
            date.fromisoformat(draft["date"]), Slot(draft["slot"]), HoldType.SOFT,
            capacity_override=True, idempotency_key=f"owner-override:{conv.id}:{int(self.clock().timestamp())}",
        )  # fmt: skip
        if not outcome.held:
            raise OwnerError(409, f"could not hold the slot: {outcome.status}")
        await self.store.set_fields(conv.id, active_hold_id=outcome.hold_id)
        return outcome.to_tool_output()

    async def _start_gift(self, sender_conv: Conversation) -> dict[str, Any]:
        """§14.8: after approval, contact the recipient ONLY with the approved template."""
        draft = sender_conv.booking_draft or {}
        missing = [k for k in ("sender_name", "recipient_name", "recipient_phone", "gift_case",
                               "package") if not draft.get(k)]  # fmt: skip
        if missing:
            raise OwnerError(409, "gift details missing: " + ", ".join(missing))
        d = await self.deps()
        package = d.catalog.packages.get(draft["package"])
        if package is None:
            raise OwnerError(409, "unknown package in the draft")
        recipient = await self.store.get_or_create(
            draft["recipient_phone"], draft["recipient_name"]
        )
        if recipient.id == sender_conv.id:
            raise OwnerError(409, "the recipient's number is the sender's number")
        fields: dict[str, Any] = {"role": "gift_recipient",
                                  "linked_conversation_id": sender_conv.id}  # fmt: skip
        if not recipient.booking_draft:
            fields["booking_draft"] = {
                "package": draft["package"],
                **({"date": draft["date"], "slot": draft["slot"]}
                   if draft.get("gift_case") in (1, 2) and draft.get("date") else {}),
                "gift_from": {"sender_name": draft["sender_name"], "gift_case": draft["gift_case"],
                              "sender_conversation_id": str(sender_conv.id)},
            }  # fmt: skip
        await self.store.set_fields(recipient.id, **fields)
        await self.store.set_fields(sender_conv.id, linked_conversation_id=recipient.id)
        try:
            await self.sender.send_template(recipient.id, "gift_recipient_intro", {
                "sender_name": draft["sender_name"], "package": package.name_ar})  # fmt: skip
        except WhatsAppError as exc:
            raise OwnerError(502, f"could not send the gift message: {exc}") from exc
        return {"recipient_conversation_id": str(recipient.id), "template": "gift_recipient_intro"}

    # ------------------------------------------------------------------- conversation
    async def takeover(self, conversation_id: UUID) -> dict[str, Any]:
        conv = await self._conv(conversation_id)
        await self.store.set_fields(conv.id, mode=ConversationMode.HUMAN.value)
        return {"mode": "human"}

    async def handback(self, conversation_id: UUID, note: str | None) -> dict[str, Any]:
        conv = await self._conv(conversation_id)
        open_blocking = [a for a in await self.store.alerts_for(conv.id, 50)
                         if a.status == "open" and a.blocking]  # fmt: skip
        mode = ConversationMode.WAITING_OWNER if open_blocking else ConversationMode.BOT
        await self.store.set_fields(conv.id, mode=mode.value)
        if note and mode is ConversationMode.BOT:
            self._spawn(self._run_followup(conv.id, f"The team handed the conversation back to "
                                                    f"you. Team note: {note}"))  # fmt: skip
        return {"mode": mode.value}

    async def send_message(self, conversation_id: UUID, text: str) -> dict[str, Any]:
        await self._conv(conversation_id)
        if not text.strip():
            raise OwnerError(422, "empty message")
        try:
            r = await self.customers.send_now(conversation_id, text.strip(), author="owner")
        except OutsideWindowError as exc:
            raise OwnerError(409, "outside the 24h window: only templates can be sent") from exc
        return {"message_id": str(r.message.id)}

    async def send_payment_link(self, conversation_id: UUID, url: str) -> dict[str, Any]:
        conv = await self._conv(conversation_id)
        if not url.startswith("https://"):
            raise OwnerError(422, "the payment link must start with https://")
        d = await self.deps()
        holds = [h for h in await d.holds.active_for_conversation(conv.id)
                 if h.hold_type is HoldType.PAYMENT]  # fmt: skip
        if not holds:
            raise OwnerError(409, "no active payment hold: the customer has not submitted "
                                  "a booking for payment, or the hold expired")  # fmt: skip
        until = max(h.expires_at for h in holds).astimezone(KUWAIT_TZ).strftime("%H:%M")
        text = PAYMENT_LINK[lang(conv.language)].format(url=url, until=until)
        try:
            r = await self.customers.send_now(conv.id, text, author="owner")
        except OutsideWindowError as exc:
            raise OwnerError(409, "outside the 24h window: send the link with a template") from exc
        for a in await self.store.alerts_for(conv.id, 50):
            if a.status == "open" and a.reason == EscalationReason.BOOKING_READY_FOR_PAYMENT:
                await self.store.update_alert(a.id, status="resolved", owner_note="payment link sent",
                                              resolved_by="owner", resolved_at=self.clock())  # fmt: skip
        return {"message_id": str(r.message.id), "hold_until": until}

    async def confirm_deema(self, conversation_id: UUID, note: str | None, by: str) -> dict:
        """The owner checked the Deema notice. The booking itself is created when the owner
        completes the order in Shopify (same webhook path); the customer is told it's received."""
        conv = await self._conv(conversation_id)
        proofs = [a for a in await self.store.alerts_for(conv.id, 50)
                  if a.status == "open" and a.reason == EscalationReason.PAYMENT_PROOF_RECEIVED]  # fmt: skip
        for a in proofs:
            await self.store.update_alert(a.id, status="approved", owner_note=note or "deema ok",
                                          resolved_by=by, resolved_at=self.clock())  # fmt: skip
        draft = dict(conv.booking_draft or {})
        draft["deema_confirmed_at"] = self.clock().isoformat()
        await self.store.set_fields(conv.id, booking_draft=draft)
        sent = None
        try:
            sent = await self.customers.send_now(conv.id, DEEMA_RECEIVED[lang(conv.language)],
                                                 author="owner")  # fmt: skip
        except OutsideWindowError:
            log.warning("deema_message_outside_window", conversation_id=str(conv.id))
        return {"alerts_closed": len(proofs), "customer_told": sent is not None}

    # -------------------------------------------------------------------------- drafts
    async def approve_draft(self, message_id: UUID, text: str | None = None) -> dict[str, Any]:
        m = await self.store.get_message(message_id)
        if m is None or not m.is_draft:
            raise OwnerError(404, "draft not found")
        try:
            await self.sender.send_draft(m.id, m.conversation_id, text=text)
        except OutsideWindowError as exc:
            raise OwnerError(
                409, "outside the 24h window: the draft can no longer be sent"
            ) from exc
        if text and m.text and text.strip() != m.text.strip():
            await self._learn_from_edit(m, text.strip())
        return {"sent": str(m.id)}

    async def _learn_from_edit(self, draft: StoredMessage, final: str) -> None:
        """The owner corrected the bot: her version becomes a style example (app/examples)."""
        if self.examples is None or not self.examples.enabled:
            return
        try:
            history = await self.store.recent_messages(draft.conversation_id, 30)
            before = [x for x in history if x.created_at <= draft.created_at and x.id != draft.id]
            asked: list[str] = []
            for x in reversed(before):
                if x.direction != "in":
                    break
                if x.text:
                    asked.insert(0, x.text)
            if asked:
                await self.examples.add([Example("\n".join(asked), final, "owner_edit")])
        except Exception as exc:  # noqa: BLE001 - learning never blocks sending
            log.warning("learn_from_edit_failed", error=str(exc))

    async def approve_all_drafts(self, conversation_id: UUID) -> dict[str, Any]:
        await self._conv(conversation_id)
        drafts = [
            m for m in await self.store.list_drafts(1000) if m.conversation_id == conversation_id
        ]
        for m in drafts:  # in order: text, then its images
            await self.approve_draft(m.id)
        return {"sent": len(drafts)}

    async def discard_draft(self, message_id: UUID) -> dict[str, Any]:
        if not await self.store.delete_draft(message_id):
            raise OwnerError(404, "draft not found")
        return {"discarded": str(message_id)}

    async def feedback(self, message_id: UUID, rating: int, note: str | None, by: str) -> dict:
        m = await self.store.get_message(message_id)
        if m is None or m.direction != "out":
            raise OwnerError(404, "bot message not found")
        if rating not in (-1, 1):
            raise OwnerError(422, "rating must be 1 or -1")
        await self.store.add_feedback(m.id, rating, note, by)
        return {"ok": True}

    # ------------------------------------------------------------------------ temporary rules
    async def _rules(self):
        d = await self.deps()
        if d.rules is None:
            raise OwnerError(503, "temporary rules are not available")
        return d, d.rules

    @staticmethod
    def _rule_dict(rule: Rule, d: ToolDeps) -> dict[str, Any]:
        out = {**asdict(rule), "label": rule.describe()}
        package = rule.value.get("package")
        if package in d.catalog.packages:
            out["label"] = f"Package paused: {d.catalog.packages[package].name_ar}"
        return out

    async def rules(self) -> dict[str, Any]:
        d, store = await self._rules()
        now = self.clock()
        active, recent = await asyncio.gather(store.active(now), store.recent(30))
        return {
            "active": [self._rule_dict(r, d) for r in active],
            "recent": [self._rule_dict(r, d) for r in recent if not r.active(now)],
            "packages": [{"key": k, "name_ar": p.name_ar, "name_en": p.name_en}
                         for k, p in d.catalog.packages.items()],
        }  # fmt: skip

    async def add_rule(self, kind: str, value: dict | None, ends_at: datetime | None,
                       by: str) -> dict[str, Any]:  # fmt: skip
        d, store = await self._rules()
        try:
            clean = validate(kind, value, set(d.catalog.packages))
        except RuleError as exc:
            raise OwnerError(422, str(exc)) from exc
        now = self.clock()
        if ends_at is not None:
            if ends_at.tzinfo is None:
                raise OwnerError(422, "ends_at needs a time zone")
            if ends_at <= now:
                raise OwnerError(422, "ends_at is in the past")
        if kind != RuleKind.NOTE:  # a switch that is already on is not added twice
            for r in await store.active(now):
                if r.kind == kind and r.value == clean:
                    return {**self._rule_dict(r, d), "already_active": True}
        rule = await store.add(kind, clean, by, ends_at)
        log.info("owner_rule_added", kind=kind, value=clean, by=by)
        return self._rule_dict(rule, d)

    async def cancel_rule(self, rule_id: UUID, by: str) -> dict[str, Any]:
        d, store = await self._rules()
        rule = await store.cancel(rule_id, by, self.clock())
        if rule is None:
            raise OwnerError(404, "rule not found or already ended")
        log.info("owner_rule_cancelled", kind=rule.kind, by=by)
        return self._rule_dict(rule, d)

    # ------------------------------------------------------------------------ Inbox extras
    async def snapshot(self) -> dict[str, Any]:
        """Everything the Inbox header needs, in one request: open decisions, active rules,
        reply mode (the reads run in parallel)."""
        d = await self.deps()
        alerts, rules = await asyncio.gather(self.alerts("open"), d.rules.active(self.clock())
                                             if d.rules else asyncio.sleep(0, []))  # fmt: skip
        return {
            "alerts": alerts,
            "rules": [self._rule_dict(r, d) for r in rules],
            "bot_mode": d.catalog.settings.get("bot_mode"),
        }

    async def settings_view(self) -> dict[str, Any]:
        d = await self.deps()
        st = d.catalog.settings
        return {
            "editable": {k: {"value": st.get(k), "choices": sorted(v)} for k, v in EDITABLE.items()},
            "info": {k: st.get(k) for k in ("model_main", "model_effort", "morning_window",
                                            "evening_window", "soft_hold_minutes",
                                            "payment_hold_minutes", "owner_alert_reminder_minutes")},
        }  # fmt: skip

    async def set_setting(self, key: str, value: Any, by: str) -> dict[str, Any]:
        if key not in EDITABLE or value not in EDITABLE[key]:
            raise OwnerError(422, f"{key} cannot be set to {value!r}")
        if self.bot_settings is None:
            raise OwnerError(503, "settings are not available")
        await self.bot_settings.set(key, value)
        if self.refresh_knowledge:
            self.refresh_knowledge()
        log.info("owner_setting_changed", key=key, value=value, by=by)
        return await self.settings_view()

    async def stats(self) -> dict[str, Any]:
        d = await self.deps()
        now = self.clock()
        today = now.astimezone(KUWAIT_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        month = today.replace(day=1)
        convs, alerts, usage, holds, drafts = await asyncio.gather(
            self.store.list_conversations(1000), self.store.list_alerts(None, 1000),
            self.tool_logs.model_usage(month), d.holds.status_counts(month),
            self.store.list_drafts(1000))  # fmt: skip

        def active_since(t: datetime) -> int:
            return sum(1 for c in convs if c.last_customer_msg_at and c.last_customer_msg_at >= t)

        recent = [a for a in alerts if a.created_at >= now - timedelta(days=30)]
        answered = [(a.resolved_at - a.created_at).total_seconds() / 60
                    for a in recent if a.resolved_at and a.status != "open"]  # fmt: skip
        cost = 0.0
        for model, tokens, _turn in usage:
            try:
                cost += float(call_cost(tokens, model))
            except KeyError:
                continue  # an unknown model is left out rather than guessed
        replies = len({turn for _m, _t, turn in usage if turn})
        return {
            "chats_today": active_since(today),
            "chats_7_days": active_since(today - timedelta(days=6)),
            "chats_this_month": active_since(month),
            "modes": dict(Counter(c.mode for c in convs)),
            "open_alerts": sum(1 for a in alerts if a.status == "open"),
            "alerts_30_days": dict(Counter(a.reason for a in recent).most_common()),
            "owner_answer_minutes_median": round(statistics.median(answered), 1)
            if answered
            else None,
            "drafts_waiting": len(drafts),
            "holds_this_month": holds,
            "paid_whatsapp_bookings_this_month": holds.get("converted", 0),
            "ai_cost_this_month_usd": round(cost, 2),
            "ai_replies_this_month": replies,
            "ai_cost_per_reply_usd": round(cost / replies, 4) if replies else None,
        }

    async def media_file(self, message_id: UUID) -> tuple[Path, str]:
        """A customer's photo/document (e.g. a Deema receipt), only from the inbound folder."""
        m = await self.store.get_message(message_id)
        if m is None or not m.local_file or self.media_dir is None:
            raise OwnerError(404, "no file for this message")

        def locate() -> Path | None:
            root = (self.media_dir / "inbound").resolve()
            path = Path(m.local_file).resolve()  # as written by ingest (relative to the app dir)
            return path if root in path.parents and path.is_file() else None

        path = await asyncio.to_thread(locate)
        if path is None:
            raise OwnerError(404, "no file for this message")
        return path, m.kind
