"""Outbound messages (spec §6): 24h window, templates, media, draft mode, storage.

- Free text / images only within 24h of the customer's last message; otherwise a template.
- Draft mode (bot_mode = draft): the reply is stored with is_draft = true and NOT sent;
  the owner approves it in the AI Inbox (Phase 5).
- Every sent message is stored with its wa_message_id; delivery statuses arrive by webhook.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.clients.whatsapp import OutsideWindowError, WhatsAppClient, WhatsAppError
from app.logging import log
from app.media.library import MediaLibrary
from app.repositories.conversations import Conversation, ConversationStore, StoredMessage
from app.whatsapp.templates import get_template

WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class SendResult:
    message: StoredMessage
    sent: bool  # False for drafts


class Sender:
    def __init__(
        self,
        whatsapp: WhatsAppClient,
        store: ConversationStore,
        media: MediaLibrary,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.whatsapp = whatsapp
        self.store = store
        self.media = media
        self.clock = clock

    def in_window(self, conversation: Conversation) -> bool:
        last = conversation.last_customer_msg_at
        return last is not None and self.clock() - last < WINDOW

    async def _conversation(self, conversation_id: UUID) -> Conversation:
        conv = await self.store.get(conversation_id)
        if conv is None:
            raise LookupError(f"conversation {conversation_id} not found")
        return conv

    async def _stored(self, conv: Conversation, kind: str, text: str | None, media_id: str | None,
                      wa_id: str | None, draft: bool, author: str = "bot") -> SendResult:  # fmt: skip
        now = self.clock()
        msg = await self.store.add_message(
            conv.id, "out", kind, text=text, media_id=media_id, wa_message_id=wa_id,
            is_draft=draft, wa_status=None if draft else "accepted", created_at=now, author=author,
        )  # fmt: skip
        if not draft:
            await self.store.touch(conv.id, bot_at=now)
        return SendResult(msg, not draft)

    async def send_text(
        self, conversation_id: UUID, text: str, draft: bool = False, author: str = "bot"
    ) -> SendResult:
        conv = await self._conversation(conversation_id)
        if draft:
            return await self._stored(conv, "text", text, None, None, True, author)
        if not self.in_window(conv):
            raise OutsideWindowError("outside the 24h window: use a template")
        wa_id = await self.whatsapp.send_text(conv.phone, text)
        return await self._stored(conv, "text", text, None, wa_id, False, author)

    async def send_media(
        self, conversation_id: UUID, media_id: str, draft: bool = False
    ) -> SendResult:
        conv = await self._conversation(conversation_id)
        item = await self.media.item(media_id)  # unknown id → MediaMissingError even for drafts
        if draft:
            return await self._stored(conv, "image", item.caption_ar, media_id, None, True)
        if not self.in_window(conv):
            raise OutsideWindowError("outside the 24h window: use a template")
        wa_id = await self._send_image(conv, media_id, item.caption_ar)
        return await self._stored(conv, "image", item.caption_ar, media_id, wa_id, False)

    async def _send_image(self, conv: Conversation, media_id: str, caption: str | None) -> str:
        """Send with the saved upload; if WhatsApp refuses it (expired, deleted, or a test
        leftover), upload the file again and retry once."""
        try:
            return await self.whatsapp.send_image(
                conv.phone, await self.media.wa_media_id(media_id), caption
            )
        except OutsideWindowError:
            raise
        except WhatsAppError as exc:
            log.warning("media_resend_fresh_upload", media_id=media_id, error=str(exc))
            fresh = await self.media.wa_media_id(media_id, fresh=True)
            return await self.whatsapp.send_image(conv.phone, fresh, caption)

    async def text_or_template(
        self, conversation_id: UUID, text: str, template: str, values: dict[str, str],
        draft: bool = False, author: str = "system",
    ) -> SendResult:  # fmt: skip
        """Free text inside the 24h window (a draft in draft mode); the template outside it."""
        conv = await self._conversation(conversation_id)
        if self.in_window(conv):
            return await self.send_text(conversation_id, text, draft=draft, author=author)
        return await self.send_template(conversation_id, template, values, author=author)

    async def send_template(
        self, conversation_id: UUID, name: str, values: dict[str, str], author: str = "system"
    ) -> SendResult:
        """Allowed at any time (Meta-approved templates). Never a draft."""
        conv = await self._conversation(conversation_id)
        template = get_template(name)
        params = template.render_params(values)
        wa_id = await self.whatsapp.send_template(
            conv.phone, template.name, template.language, params
        )
        body = template.draft_body
        for i, p in enumerate(params, start=1):
            body = body.replace(f"{{{{{i}}}}}", p)
        return await self._stored(conv, "template", body, None, wa_id, False, author)

    async def send_draft(
        self, message_id: UUID, conversation_id: UUID, text: str | None = None
    ) -> SendResult:
        """Owner approved a draft (optionally edited): send it now and mark it as sent."""
        conv = await self._conversation(conversation_id)
        draft = await self.store.get_message(message_id)
        if draft is None or not draft.is_draft or draft.conversation_id != conversation_id:
            raise LookupError("draft not found")
        if text is not None and draft.kind == "text":
            await self.store.update_message(draft.id, text=text)
            draft = replace(draft, text=text)
        if not self.in_window(conv):
            raise OutsideWindowError("outside the 24h window: use a template")
        if draft.kind == "image" and draft.media_id:
            wa_id = await self._send_image(conv, draft.media_id, draft.text)
        else:
            wa_id = await self.whatsapp.send_text(conv.phone, draft.text or "")
        now = self.clock()
        await self.store.update_message(
            draft.id, is_draft=False, wa_message_id=wa_id, wa_status="accepted"
        )
        await self.store.touch(conv.id, bot_at=now)
        return SendResult(draft, True)
