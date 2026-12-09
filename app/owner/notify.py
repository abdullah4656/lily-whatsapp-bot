"""Messages the system sends on its own: to the owner (WhatsApp alerts) and to customers
(reminders, expiry, confirmation…).

Customer messages follow bot_mode: in draft mode they are stored as drafts for the owner (nothing
automatic reaches a customer during the draft period); in auto mode free text inside the 24h
window, the Meta template outside it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.clients.whatsapp import OutsideWindowError, WhatsAppClient
from app.logging import log
from app.owner.texts import REASON_AR
from app.repositories.conversations import Alert, Conversation
from app.whatsapp.sender import Sender, SendResult
from app.whatsapp.templates import get_template

SettingsProvider = Callable[[], Awaitable[dict[str, Any]]]


def template_param(text: str, limit: int = 900) -> str:
    """Meta rejects template parameters with new lines, tabs or more than 4 spaces in a row."""
    clean = re.sub(r"\s+", " ", text).strip()
    return clean[: limit - 1] + "…" if len(clean) > limit else clean


class OwnerNotifier:
    """WhatsApp alerts to OWNER_WHATSAPP_NUMBER, always with the `owner_alert` template (the
    owner's number is usually outside the 24h window). Without a number: Inbox only."""

    def __init__(self, whatsapp: WhatsAppClient, owner_phone: str | None) -> None:
        self.whatsapp = whatsapp
        self.owner_phone = owner_phone

    @property
    def enabled(self) -> bool:
        return bool(self.owner_phone)

    def _summary(self, alert: Alert, conv: Conversation | None, prefix: str) -> str:
        who = f"{conv.customer_name or ''} ({conv.phone})".strip() if conv else ""
        reason = REASON_AR.get(alert.reason, alert.reason)
        return template_param(f"{prefix}{reason} – {who} – {alert.summary}")

    async def _send(self, summary: str) -> bool:
        if not self.enabled:
            return False
        t = get_template("owner_alert")
        try:
            await self.whatsapp.send_template(self.owner_phone, t.name, t.language, [summary])
            return True
        except Exception as exc:  # noqa: BLE001 - retried on the next job run
            log.warning("owner_alert_failed", error=str(exc))
            return False

    async def alert(self, alert: Alert, conv: Conversation | None) -> bool:
        return await self._send(self._summary(alert, conv, "🔔 "))

    async def reminder(self, alert: Alert, conv: Conversation | None) -> bool:
        return await self._send(self._summary(alert, conv, "⏰ تذكير (بدون رد 15 دقيقة): "))


class CustomerNotifier:
    def __init__(self, sender: Sender, settings: SettingsProvider) -> None:
        self.sender = sender
        self.settings = settings

    async def draft_mode(self) -> bool:
        return str((await self.settings()).get("bot_mode", "draft")) != "auto"

    async def send(
        self,
        conv: Conversation,
        text: str,
        template: str | None = None,
        values: dict[str, str] | None = None,
        inside_window_only: bool = False,
    ) -> SendResult | None:
        """None when nothing could be sent (human mode, or outside the window without a
        template / with inside_window_only)."""
        if conv.mode == "human":
            return None
        if await self.draft_mode():
            return await self.sender.send_text(conv.id, text, draft=True, author="system")
        if self.sender.in_window(conv):
            return await self.sender.send_text(conv.id, text, author="system")
        if inside_window_only or not template:
            return None
        try:
            return await self.sender.send_template(conv.id, template, values or {})
        except (OutsideWindowError, ValueError) as exc:
            log.warning("customer_template_failed", template=template, error=str(exc))
            return None

    async def send_now(self, conversation_id: UUID, text: str, author: str = "owner") -> SendResult:
        """Owner-initiated: always sent (never a draft); raises OutsideWindowError."""
        return await self.sender.send_text(conversation_id, text, author=author)
