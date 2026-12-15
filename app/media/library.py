"""Business images (spec §14.5): files in MEDIA_DIR, uploaded to WhatsApp by the bot itself.

Meta keeps an uploaded media id for 30 days; we reuse it for 25 and then upload again.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.whatsapp import WhatsAppClient
from app.seed.data import MEDIA

REUSE_FOR = timedelta(days=25)


class MediaMissingError(LookupError):
    """Unknown media id, or the file is not on disk yet ([TODO-CLIENT] images)."""


@dataclass(frozen=True)
class MediaItem:
    id: str
    file_name: str
    mime: str
    caption_ar: str | None = None
    wa_media_id: str | None = None
    wa_media_uploaded_at: datetime | None = None


class MediaStore(ABC):
    @abstractmethod
    async def get(self, media_id: str) -> MediaItem | None: ...

    @abstractmethod
    async def set_uploaded(self, media_id: str, wa_media_id: str, at: datetime) -> None: ...


class InMemoryMediaStore(MediaStore):
    def __init__(self, items: list[MediaItem] | None = None) -> None:
        if items is None:
            items = [MediaItem(m["id"], m["file_name"], m["mime"], m["caption_ar"]) for m in MEDIA]
        self.items = {m.id: m for m in items}

    async def get(self, media_id: str) -> MediaItem | None:
        return self.items.get(media_id)

    async def set_uploaded(self, media_id: str, wa_media_id: str, at: datetime) -> None:
        self.items[media_id] = replace(
            self.items[media_id], wa_media_id=wa_media_id, wa_media_uploaded_at=at
        )


class PostgresMediaStore(MediaStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def get(self, media_id: str) -> MediaItem | None:
        async with self._sessions() as s:
            r = (await s.execute(text(
                "select id, file_name, mime, caption_ar, wa_media_id, wa_media_uploaded_at "
                "from bot.media where id = :i"), {"i": media_id})).first()  # fmt: skip
        return MediaItem(*r) if r else None

    async def set_uploaded(self, media_id: str, wa_media_id: str, at: datetime) -> None:
        async with self._sessions() as s, s.begin():
            await s.execute(
                text(
                    "update bot.media set wa_media_id = :w, wa_media_uploaded_at = :a where id = :i"
                ),
                {"w": wa_media_id, "a": at, "i": media_id},
            )


class MediaLibrary:
    def __init__(
        self,
        store: MediaStore,
        whatsapp: WhatsAppClient,
        media_dir: Path,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store = store
        self.whatsapp = whatsapp
        self.media_dir = Path(media_dir)
        self.clock = clock

    async def item(self, media_id: str) -> MediaItem:
        item = await self.store.get(media_id)
        if item is None:
            raise MediaMissingError(f"unknown media id: {media_id}")
        return item

    async def available(self, media_id: str) -> bool:
        """Known id and (a reusable upload or) the file is on disk."""
        item = await self.store.get(media_id)
        if item is None:
            return False
        if (
            item.wa_media_id
            and item.wa_media_uploaded_at
            and self.clock() - item.wa_media_uploaded_at < REUSE_FOR
        ):
            return True
        return await asyncio.to_thread((self.media_dir / item.file_name).is_file)

    async def wa_media_id(self, media_id: str, fresh: bool = False) -> str:
        """The WhatsApp id of an image: the saved upload while it is reusable, else a new upload.
        fresh=True always uploads again (WhatsApp refused the saved id)."""
        item = await self.item(media_id)
        now = self.clock()
        if (
            not fresh
            and item.wa_media_id
            and item.wa_media_uploaded_at
            and now - item.wa_media_uploaded_at < REUSE_FOR
        ):
            return item.wa_media_id
        path = self.media_dir / item.file_name
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except (FileNotFoundError, IsADirectoryError):
            raise MediaMissingError(f"file not found for {media_id}: {path}") from None
        wa_id = await self.whatsapp.upload_media(data, item.mime, item.file_name)
        await self.store.set_uploaded(media_id, wa_id, now)
        return wa_id
