"""Inbound pipeline (spec §6): dedupe → store → read receipt → voice/media → debounce → turn.

Runs after the webhook has already answered 200.
"""

from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import UUID

from app.clients.transcriber import Transcriber
from app.clients.whatsapp import WhatsAppClient
from app.domain.enums import ConversationMode, EscalationReason
from app.logging import log
from app.repositories.conversations import Conversation, ConversationStore, StoredMessage
from app.whatsapp.debounce import Debouncer
from app.whatsapp.payloads import InboundMessage, WebhookBatch

SAVED_KINDS = {"image", "document", "video", "audio"}
PROOF_KINDS = {"image", "document"}
AWAITING_PAYMENT_STAGES = {"awaiting_payment"}
_EXT = {"audio/ogg": ".ogg", "image/jpeg": ".jpg", "image/webp": ".webp", "application/pdf": ".pdf"}


class TurnHandler(Protocol):
    async def __call__(self, conversation: Conversation, messages: list[StoredMessage]) -> None: ...


def _ext(mime: str | None) -> str:
    base = (mime or "").split(";")[0].strip()
    return _EXT.get(base) or mimetypes.guess_extension(base) or ".bin"


class IngestService:
    def __init__(
        self,
        store: ConversationStore,
        whatsapp: WhatsAppClient,
        transcriber: Transcriber,
        turn_handler: TurnHandler,
        media_dir: Path,
        debounce_seconds: float = 6.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        owner_phone: str | None = None,
    ) -> None:
        # the owner's own messages are stored, never answered (compared as digits: '+965…' or '965…')
        self.owner_digits = "".join(ch for ch in owner_phone or "" if ch.isdigit()) or None
        # set by the wiring: text → reply for the owner's "#…" commands (temporary rules)
        self.owner_commands: Callable[[str], Awaitable[str]] | None = None
        self.store = store
        self.whatsapp = whatsapp
        self.transcriber = transcriber
        self.turn_handler = turn_handler
        self.inbound_dir = Path(media_dir) / "inbound"
        self.clock = clock
        self.debouncer = Debouncer(
            self._run_turn, delay=debounce_seconds, max_wait=debounce_seconds * 5
        )

    # ------------------------------------------------------------------ batch
    async def handle_batch(self, batch: WebhookBatch) -> None:
        for status in batch.statuses:
            known = await self.store.set_status_by_wa_id(
                status.wa_message_id, status.status, status.errors or None
            )
            if status.status == "failed":
                log.warning(
                    "whatsapp_delivery_failed",
                    wa_message_id=status.wa_message_id,
                    errors=status.errors,
                )
            elif not known:
                log.debug("status_for_unknown_message", wa_message_id=status.wa_message_id)
        for message in batch.messages:
            try:
                await self.handle_message(message)
            except Exception as exc:  # noqa: BLE001 - one bad message must not drop the others
                log.exception("ingest_failed", wa_message_id=message.wa_message_id, error=str(exc))

    async def handle_message(self, m: InboundMessage) -> StoredMessage | None:
        conv = await self.store.get_or_create(m.phone, m.profile_name)
        stored = await self.store.add_message(
            conv.id, "in", m.kind, text=m.text, media_id=m.media_id,
            wa_message_id=m.wa_message_id, created_at=m.timestamp,
        )  # fmt: skip
        if stored is None:
            log.info("duplicate_message", wa_message_id=m.wa_message_id)
            return None
        await self.store.touch(conv.id, customer_at=m.timestamp)
        await self._mark_read(m.wa_message_id)

        if m.kind in SAVED_KINDS and m.media_id:
            stored = await self._save_media(conv, stored, m)
        if m.kind in PROOF_KINDS and conv.stage in AWAITING_PAYMENT_STAGES:
            await self.store.create_alert(
                conv.id,
                EscalationReason.PAYMENT_PROOF_RECEIVED,
                f"{conv.customer_name or conv.phone} sent a {m.kind} while awaiting payment",
                {"message_id": str(stored.id), "local_file": stored.local_file},
            )

        if self.owner_digits and m.phone.lstrip("+") == self.owner_digits:
            if self.owner_commands and m.text and m.text.lstrip().startswith("#"):
                await self._owner_command(m)
            return stored
        if conv.mode != ConversationMode.HUMAN and m.starts_turn:
            self.debouncer.touch(conv.id)
        return stored

    async def _owner_command(self, m: InboundMessage) -> None:
        """#pause deema, #note … from the owner's WhatsApp (app/owner/commands.py)."""
        try:
            reply = await self.owner_commands(m.text)
            await self.whatsapp.send_text(m.phone, reply)
        except Exception as exc:  # noqa: BLE001 - a command failure never breaks ingest
            log.warning("owner_command_failed", error=str(exc))

    async def _mark_read(self, wa_message_id: str) -> None:
        try:
            await self.whatsapp.mark_read(wa_message_id)
        except Exception as exc:  # noqa: BLE001 - a read receipt is never worth failing for
            log.warning("mark_read_failed", error=str(exc))

    async def _save_media(
        self, conv: Conversation, stored: StoredMessage, m: InboundMessage
    ) -> StoredMessage:
        try:
            data, mime = await self.whatsapp.download_media(m.media_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("media_download_failed", wa_message_id=m.wa_message_id, error=str(exc))
            return stored
        folder = self.inbound_dir / str(conv.id)
        path = folder / f"{m.wa_message_id.replace('/', '_')}{_ext(mime or m.mime)}"

        def write() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(write)
        fields: dict = {"local_file": str(path)}
        if m.kind == "audio":
            try:
                transcript = await self.transcriber.transcribe(data, mime or m.mime or "audio/ogg")
                fields["text"] = transcript or None
            except Exception as exc:  # noqa: BLE001 - the turn handler asks the customer to type
                log.warning("transcription_failed", wa_message_id=m.wa_message_id, error=str(exc))
        await self.store.update_message(stored.id, **fields)
        return replace(stored, **fields)

    # ------------------------------------------------------------------ turns
    async def _run_turn(self, conversation_id: UUID) -> None:
        conv = await self.store.get(conversation_id)
        if conv is None or conv.mode == ConversationMode.HUMAN:
            return
        messages = await self.store.unanswered(conversation_id)
        if not messages:
            return
        await self.turn_handler(conv, messages)

    async def recover(self, window: timedelta = timedelta(minutes=15)) -> list[UUID]:
        """After a restart: answer customers whose last message is still unanswered."""
        pending = await self.store.pending_turns(self.clock() - window)
        for conv_id in pending:
            self.debouncer.touch(conv_id)
        return pending


# --------------------------------------------------------------- simple handlers
def describe(m: StoredMessage) -> str:
    if m.text:
        return m.text
    return {
        "audio": "[voice note, not transcribed]",
        "image": "[image]",
        "document": "[document]",
    }.get(m.kind, f"[{m.kind}]")


class EchoTurnHandler:
    """Phase 3 test bot: repeats what it received (one reply per debounced turn)."""

    def __init__(self, send_text: Callable[[UUID, str], Awaitable[object]]) -> None:
        self.send_text = send_text

    async def __call__(self, conversation: Conversation, messages: list[StoredMessage]) -> None:
        lines = "\n".join(f"• {describe(m)}" for m in messages)
        await self.send_text(
            conversation.id, f"🤖 (test) وصلني منك {len(messages)} رسالة:\n{lines}"
        )


class SilentTurnHandler:
    async def __call__(self, conversation: Conversation, messages: list[StoredMessage]) -> None:
        return None
