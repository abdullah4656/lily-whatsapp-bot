"""Inbound pipeline (spec §6): read receipt → dedupe → store → voice/media → debounce → turn
(with a "typing…" bubble while an automatic reply is being written).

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
TYPING_REFRESH_SECONDS = 20.0  # Meta drops the bubble after 25 s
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
        # set by the wiring: True when replies go out by themselves (bot_mode auto), so the
        # customer sees "typing…"; in draft mode nothing is sent until the owner approves
        self.show_typing: Callable[[], Awaitable[bool]] | None = None
        self.typing_refresh = TYPING_REFRESH_SECONDS
        self._read_ids: dict[str, None] = {}  # recent receipts (Meta redelivers)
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
        # blue ticks first: the database work below can take a moment
        if m.wa_message_id not in self._read_ids:
            self._read_ids[m.wa_message_id] = None
            if len(self._read_ids) > 500:
                self._read_ids.pop(next(iter(self._read_ids)))
            await self._mark_read(m.wa_message_id)
        conv = await self.store.get_or_create(m.phone, m.profile_name)
        stored = await self.store.add_message(
            conv.id, "in", m.kind, text=m.text, media_id=m.media_id,
            wa_message_id=m.wa_message_id, created_at=m.timestamp,
            reply_to=await self._quoted(m.reply_to),
        )  # fmt: skip
        if stored is None:
            log.info("duplicate_message", wa_message_id=m.wa_message_id)
            return None
        await self.store.touch(conv.id, customer_at=m.timestamp)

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

    async def _quoted(self, wa_message_id: str | None) -> str | None:
        """What a WhatsApp reply quotes, so "ابي هذا" on our Rose image means Diyafa Rose."""
        if not wa_message_id:
            return None
        try:
            q = await self.store.get_by_wa_id(wa_message_id)
        except Exception as exc:  # noqa: BLE001 - the message is saved without it
            log.warning("reply_lookup_failed", error=str(exc))
            return None
        if q is None:
            return "unknown"  # older than the bot, or never stored
        who = "ours" if q.direction == "out" else "theirs"
        if q.media_id and q.direction == "out":
            return f"image:{q.media_id}"
        return f"text:{who}:{(q.text or f'[{q.kind}]')[:120]}"

    async def _owner_command(self, m: InboundMessage) -> None:
        """#pause deema, #note … from the owner's WhatsApp (app/owner/commands.py)."""
        try:
            reply = await self.owner_commands(m.text)
            await self.whatsapp.send_text(m.phone, reply)
        except Exception as exc:  # noqa: BLE001 - a command failure never breaks ingest
            log.warning("owner_command_failed", error=str(exc))

    async def _mark_read(self, wa_message_id: str, typing: bool = False) -> None:
        try:
            await self.whatsapp.mark_read(wa_message_id, typing=typing)
        except Exception as exc:  # noqa: BLE001 - a read receipt is never worth failing for
            log.warning("mark_read_failed", typing=typing, error=str(exc))

    async def _typing_while(self, wa_message_id: str | None, work: Awaitable[None]) -> None:
        """Run the turn; keep "typing…" visible meanwhile when replies are automatic."""
        show = False
        if wa_message_id and self.show_typing:
            try:
                show = await self.show_typing()
            except Exception as exc:  # noqa: BLE001
                log.warning("show_typing_failed", error=str(exc))
        if not show:
            await work
            return

        async def keep_typing() -> None:
            while True:
                await self._mark_read(wa_message_id, typing=True)
                await asyncio.sleep(self.typing_refresh)

        bubble = asyncio.create_task(keep_typing())
        try:
            await work
        finally:
            bubble.cancel()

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
        last_wa = next((x.wa_message_id for x in reversed(messages) if x.wa_message_id), None)
        await self._typing_while(last_wa, self.turn_handler(conv, messages))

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
