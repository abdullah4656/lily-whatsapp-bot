"""WhatsAppClient: Meta WhatsApp Cloud API (Graph API).

Returns the wa_message_id of every sent message. Phone numbers are E.164 in the app
('+965…'); the API wants digits only.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx

from app.logging import log

# Meta error codes: 131047 = more than 24h since the customer's last message (re-engagement).
OUTSIDE_WINDOW_CODES = {131047}


class WhatsAppError(RuntimeError):
    def __init__(self, message: str, code: int | None = None, details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class OutsideWindowError(WhatsAppError):
    """Free-form messages are only allowed within 24h of the customer's last message."""


@dataclass
class SentMessage:
    to: str
    kind: str  # text | image | template | read
    payload: dict[str, Any] = field(default_factory=dict)
    wa_message_id: str | None = None


class WhatsAppClient(ABC):
    @abstractmethod
    async def send_text(self, to: str, text: str) -> str: ...

    @abstractmethod
    async def send_image(self, to: str, wa_media_id: str, caption: str | None = None) -> str: ...

    @abstractmethod
    async def send_template(self, to: str, name: str, language: str, params: list[str]) -> str: ...

    @abstractmethod
    async def upload_media(self, file_bytes: bytes, mime: str, filename: str = "file") -> str: ...

    @abstractmethod
    async def download_media(self, wa_media_id: str) -> tuple[bytes, str]: ...

    @abstractmethod
    async def mark_read(self, wa_message_id: str, typing: bool = False) -> None:
        """Blue ticks; with typing=True also the "typing…" bubble (Meta hides it after 25 s
        or when our next message arrives)."""


class FakeWhatsAppClient(WhatsAppClient):
    def __init__(self) -> None:
        self.sent: list[SentMessage] = []
        self.uploaded: dict[str, bytes] = {}
        self.inbound_media: dict[str, tuple[bytes, str]] = {}
        self.read: list[str] = []
        self.typing: list[str] = []
        self.fail_next: WhatsAppError | None = None
        self._run = uuid4().hex[:8]  # ids stay unique across clients sharing one database

    def _record(self, to: str, kind: str, payload: dict[str, Any]) -> str:
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        wa_id = f"wamid.fake.{self._run}.{len(self.sent) + 1}"
        self.sent.append(SentMessage(to, kind, payload, wa_id))
        return wa_id

    async def send_text(self, to: str, text: str) -> str:
        return self._record(to, "text", {"text": text})

    async def send_image(self, to: str, wa_media_id: str, caption: str | None = None) -> str:
        return self._record(to, "image", {"media_id": wa_media_id, "caption": caption})

    async def send_template(self, to: str, name: str, language: str, params: list[str]) -> str:
        return self._record(to, "template", {"name": name, "language": language, "params": params})

    async def upload_media(self, file_bytes: bytes, mime: str, filename: str = "file") -> str:
        media_id = f"fake-media-{len(self.uploaded) + 1}"
        self.uploaded[media_id] = file_bytes
        return media_id

    async def download_media(self, wa_media_id: str) -> tuple[bytes, str]:
        if wa_media_id not in self.inbound_media:
            raise WhatsAppError(f"unknown media {wa_media_id}")
        return self.inbound_media[wa_media_id]

    async def mark_read(self, wa_message_id: str, typing: bool = False) -> None:
        (self.typing if typing else self.read).append(wa_message_id)


def _digits(phone: str) -> str:
    return "".join(ch for ch in phone if ch.isdigit())


class RealWhatsAppClient(WhatsAppClient):
    def __init__(
        self,
        token: str,
        phone_number_id: str,
        api_version: str = "v24.0",
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 0.5,
    ) -> None:
        self._base = f"https://graph.facebook.com/{api_version}"
        self._phone_id = phone_number_id
        self._retry_delay = retry_delay
        self._client = httpx.AsyncClient(
            timeout=timeout, headers={"Authorization": f"Bearer {token}"}, transport=transport
        )

    async def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        last: Exception | None = None
        for attempt in range(3):
            try:
                r = await self._client.request(method, url, **kw)
            except httpx.TransportError as exc:
                last = exc
            else:
                if r.status_code < 400:
                    return r
                err = self._error(r)
                if r.status_code < 500 and r.status_code != 429:
                    raise err  # client errors are not retried
                last = err
            log.warning("whatsapp_retry", attempt=attempt + 1, error=str(last))
            await asyncio.sleep(self._retry_delay * (attempt + 1))
        raise WhatsAppError(f"whatsapp request failed: {last}") from last

    @staticmethod
    def _error(r: httpx.Response) -> WhatsAppError:
        try:
            e = r.json().get("error", {})
        except ValueError:
            e = {}
        code = e.get("code")
        msg = f"whatsapp {r.status_code}: {e.get('message', r.text[:200])}"
        cls = OutsideWindowError if code in OUTSIDE_WINDOW_CODES else WhatsAppError
        return cls(msg, code, e.get("error_data"))

    async def _send(self, payload: dict[str, Any]) -> str:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", **payload}
        r = await self._request("POST", f"{self._base}/{self._phone_id}/messages", json=body)
        return r.json()["messages"][0]["id"]

    async def send_text(self, to: str, text: str) -> str:
        return await self._send(
            {"to": _digits(to), "type": "text", "text": {"body": text, "preview_url": False}}
        )

    async def send_image(self, to: str, wa_media_id: str, caption: str | None = None) -> str:
        image: dict[str, Any] = {"id": wa_media_id}
        if caption:
            image["caption"] = caption
        return await self._send({"to": _digits(to), "type": "image", "image": image})

    async def send_template(self, to: str, name: str, language: str, params: list[str]) -> str:
        template: dict[str, Any] = {"name": name, "language": {"code": language}}
        if params:
            template["components"] = [
                {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}
            ]
        return await self._send({"to": _digits(to), "type": "template", "template": template})

    async def upload_media(self, file_bytes: bytes, mime: str, filename: str = "file") -> str:
        r = await self._request(
            "POST",
            f"{self._base}/{self._phone_id}/media",
            data={"messaging_product": "whatsapp", "type": mime},
            files={"file": (filename, file_bytes, mime)},
        )
        return r.json()["id"]

    async def download_media(self, wa_media_id: str) -> tuple[bytes, str]:
        meta = (await self._request("GET", f"{self._base}/{wa_media_id}")).json()
        r = await self._request("GET", meta["url"])
        return r.content, meta.get("mime_type") or r.headers.get(
            "content-type", "application/octet-stream"
        )

    async def mark_read(self, wa_message_id: str, typing: bool = False) -> None:
        body: dict[str, Any] = {
            "messaging_product": "whatsapp", "status": "read", "message_id": wa_message_id,
        }  # fmt: skip
        if typing:
            body["typing_indicator"] = {"type": "text"}
        await self._request("POST", f"{self._base}/{self._phone_id}/messages", json=body)

    async def aclose(self) -> None:
        await self._client.aclose()
