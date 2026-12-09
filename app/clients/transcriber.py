"""Transcriber: voice note → text (Arabic / Gulf).

RealTranscriber talks to any OpenAI-compatible POST {base}/audio/transcriptions endpoint
(OpenAI, Groq, …): provider and model are config, not code. [CLIENT DECISION: provider]
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod

import httpx

from app.logging import log

# WhatsApp voice notes are OGG/Opus.
_EXT = {
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/amr": "amr",
}


class TranscriptionError(RuntimeError):
    pass


class Transcriber(ABC):
    @abstractmethod
    async def transcribe(self, audio: bytes, mime: str) -> str: ...


class FakeTranscriber(Transcriber):
    def __init__(self, text: str = "", fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.calls = 0

    async def transcribe(self, audio: bytes, mime: str) -> str:
        self.calls += 1
        if self.fail:
            raise TranscriptionError("fake failure")
        return self.text


class RealTranscriber(Transcriber):
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "whisper-1",
        language: str | None = "ar",
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 0.5,
    ) -> None:
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._model = model
        self._language = language
        self._retry_delay = retry_delay
        self._client = httpx.AsyncClient(
            timeout=timeout, headers={"Authorization": f"Bearer {api_key}"}, transport=transport
        )

    async def transcribe(self, audio: bytes, mime: str) -> str:
        base_mime = mime.split(";")[0].strip()
        filename = f"voice.{_EXT.get(base_mime, 'ogg')}"
        data = {"model": self._model, "response_format": "json"}
        if self._language:
            data["language"] = self._language  # helps with Gulf Arabic; English still comes through
        last: Exception | None = None
        for attempt in range(3):
            try:
                r = await self._client.post(
                    self._url, data=data, files={"file": (filename, audio, base_mime)}
                )
                if r.status_code < 400:
                    return (r.json().get("text") or "").strip()
                last = TranscriptionError(f"transcription {r.status_code}: {r.text[:200]}")
                if r.status_code < 500 and r.status_code != 429:
                    break
            except httpx.TransportError as exc:
                last = exc
            log.warning("transcription_retry", attempt=attempt + 1, error=str(last))
            await asyncio.sleep(self._retry_delay * (attempt + 1))
        raise TranscriptionError(str(last)) from last

    async def aclose(self) -> None:
        await self._client.aclose()
