"""Builds the app's services from settings: one place to see what talks to what."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.factory import Parts, build_ai_handler, build_parts
from app.ai.orchestrator import ModelClient, Orchestrator
from app.clients.factory import Clients
from app.config import Settings
from app.examples.store import Embedder, OpenAIEmbedder
from app.jobs.alerts import AlertJobs
from app.jobs.holds import ConversionHandler, HoldJobs
from app.jobs.listener import HoldConversionListener
from app.jobs.runner import Job, JobRunner
from app.media.library import MediaLibrary, MediaStore, PostgresMediaStore
from app.owner.commands import OwnerCommands
from app.owner.notify import CustomerNotifier, OwnerNotifier
from app.owner.service import OwnerService
from app.repositories.conversations import ConversationStore, PostgresConversationStore
from app.seed.data import SETTINGS
from app.whatsapp.ingest import EchoTurnHandler, IngestService, SilentTurnHandler, TurnHandler
from app.whatsapp.sender import Sender


@dataclass
class Services:
    clients: Clients
    conversations: ConversationStore
    media: MediaLibrary
    sender: Sender
    ingest: IngestService
    parts: Parts | None = None
    owner: OwnerService | None = None
    alert_jobs: AlertJobs | None = None
    hold_jobs: HoldJobs | None = None
    conversion: ConversionHandler | None = None
    jobs: JobRunner = field(default_factory=lambda: JobRunner([]))
    listener: HoldConversionListener | None = None


def build_embedder(settings: Settings) -> Embedder | None:
    """Embeddings for the reply examples: EMBEDDING_API_KEY, or the transcription key when both
    use the same provider. None (no examples, the bot works as before) without a key."""
    key = settings.embedding_api_key or (
        settings.transcription_api_key
        if settings.transcription_api_url.rstrip("/") == settings.embedding_api_url.rstrip("/")
        else None
    )
    if key is None or not key.get_secret_value():
        return None
    return OpenAIEmbedder(key.get_secret_value(), settings.embedding_api_url,
                          settings.embedding_model, settings.embedding_dimensions)  # fmt: skip


def build_turn_handler(
    settings: Settings,
    parts: Parts,
    conversations: ConversationStore,
    sender: Sender,
    model: ModelClient | None = None,
) -> TurnHandler:
    if settings.turn_handler == "echo":
        return EchoTurnHandler(sender.send_text)
    if settings.turn_handler == "none":
        return SilentTurnHandler()
    if settings.turn_handler == "ai":
        return build_ai_handler(settings, parts, conversations, sender, model)
    raise ValueError(f"unknown TURN_HANDLER: {settings.turn_handler} (echo | none | ai)")


def build_services(
    settings: Settings,
    clients: Clients,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    conversations: ConversationStore | None = None,
    media_store: MediaStore | None = None,
    debounce_seconds: float | None = None,
    model: ModelClient | None = None,
) -> Services:
    if conversations is None or media_store is None:
        if session_factory is None:
            raise RuntimeError("a database session factory is needed for the default stores")
        conversations = conversations or PostgresConversationStore(session_factory)
        media_store = media_store or PostgresMediaStore(session_factory)
    media = MediaLibrary(media_store, clients.whatsapp, settings.media_dir)
    sender = Sender(clients.whatsapp, conversations, media)
    parts = build_parts(settings, clients, conversations, media, session_factory,
                        embedder=None if settings.use_fake_clients else build_embedder(settings))  # fmt: skip
    handler = build_turn_handler(settings, parts, conversations, sender, model)
    ingest = IngestService(
        conversations,
        clients.whatsapp,
        clients.transcriber,
        handler,
        settings.media_dir,
        debounce_seconds=debounce_seconds
        if debounce_seconds is not None
        else float(SETTINGS["debounce_seconds"]),
        owner_phone=settings.owner_whatsapp_number,
    )

    async def bot_settings() -> dict:
        return (await parts.deps()).catalog.settings

    async def replies_are_automatic() -> bool:
        return str((await bot_settings()).get("bot_mode", "draft")) == "auto"

    ingest.show_typing = replies_are_automatic
    customers = CustomerNotifier(sender, bot_settings)
    owner_notifier = OwnerNotifier(clients.whatsapp, settings.owner_whatsapp_number)
    conversion = ConversionHandler(parts.deps, conversations, customers)
    hold_jobs = HoldJobs(parts.deps, conversations, customers, conversion)
    parts.on_slot_contested = hold_jobs.nudge_holders
    alert_jobs = AlertJobs(conversations, owner_notifier, customers, bot_settings)
    followup = (
        (lambda cid, update: handler.handle_turn(cid, owner_update=update))
        if isinstance(handler, Orchestrator)
        else None
    )
    owner = OwnerService(conversations, sender, customers, parts.deps, parts.tool_logs, followup)
    ingest.owner_commands = OwnerCommands(owner).handle  # #pause deema … from the owner's WhatsApp
    owner.bot_settings = parts.bot_settings
    owner.refresh_knowledge = parts.knowledge.invalidate
    owner.media_dir = Path(settings.media_dir)
    owner.examples = parts.examples  # drafts she edits become style examples

    jobs = JobRunner(
        [
            Job("owner_alerts", 30, alert_jobs.run_once),
            Job("holds", 60, hold_jobs.run_once),
            Job("hold_conversion_backup_poll", 120, hold_jobs.backup_poll),
        ]
        if settings.run_jobs
        else []
    )
    listener = None
    if settings.run_jobs and not settings.use_fake_clients:
        listener = HoldConversionListener(settings.effective_listen_url, conversion.handle)
    return Services(clients, conversations, media, sender, ingest, parts, owner, alert_jobs,
                    hold_jobs, conversion, jobs, listener)  # fmt: skip
