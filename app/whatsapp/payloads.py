"""Parse Meta WhatsApp Cloud API webhook payloads.

A POST can carry several entries / changes / messages / statuses; each becomes one object.
Anything unexpected is kept as kind 'unsupported' rather than dropped, so the owner sees it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

MEDIA_KINDS = {"image", "audio", "document", "video", "sticker"}


def to_e164(wa_id: str) -> str:
    digits = "".join(ch for ch in str(wa_id) if ch.isdigit())
    return f"+{digits}"


@dataclass(frozen=True)
class InboundMessage:
    wa_message_id: str
    phone: str  # E.164
    profile_name: str | None
    timestamp: datetime
    kind: str  # text | image | audio | document | video | sticker | location | contacts | interactive | reaction | unsupported
    text: str | None = None
    media_id: str | None = None
    mime: str | None = None
    filename: str | None = None
    is_voice: bool = False
    reply_to: str | None = None  # wa_message_id of the message being replied to
    raw_type: str | None = None

    @property
    def starts_turn(self) -> bool:
        """Reactions and stickers alone never need an answer."""
        return self.kind not in ("reaction", "sticker")


@dataclass(frozen=True)
class StatusUpdate:
    wa_message_id: str
    status: str  # sent | delivered | read | failed
    recipient: str
    timestamp: datetime
    errors: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class WebhookBatch:
    phone_number_id: str | None = None
    messages: list[InboundMessage] = field(default_factory=list)
    statuses: list[StatusUpdate] = field(default_factory=list)


def _ts(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (TypeError, ValueError):
        return datetime.now(tz=UTC)


def _message(m: dict[str, Any], names: dict[str, str]) -> InboundMessage:
    mtype = m.get("type", "unsupported")
    base = {
        "wa_message_id": m["id"],
        "phone": to_e164(m["from"]),
        "profile_name": names.get(m["from"]),
        "timestamp": _ts(m.get("timestamp")),
        "reply_to": (m.get("context") or {}).get("id"),
        "raw_type": mtype,
    }
    if mtype == "text":
        return InboundMessage(kind="text", text=m["text"]["body"], **base)
    if mtype in MEDIA_KINDS:
        media = m.get(mtype) or {}
        return InboundMessage(
            kind=mtype,
            text=media.get("caption"),
            media_id=media.get("id"),
            mime=media.get("mime_type"),
            filename=media.get("filename"),
            is_voice=bool(media.get("voice")),
            **base,
        )
    if mtype == "interactive":
        inter = m.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return InboundMessage(kind="interactive", text=reply.get("title"), **base)
    if mtype == "button":  # quick-reply button on a template
        return InboundMessage(kind="interactive", text=(m.get("button") or {}).get("text"), **base)
    if mtype == "location":
        loc = m.get("location") or {}
        parts = [loc.get("name"), loc.get("address")]
        coords = f"{loc.get('latitude')},{loc.get('longitude')}"
        text = " - ".join(p for p in parts if p) or coords
        return InboundMessage(kind="location", text=f"{text} ({coords})", **base)
    if mtype == "contacts":
        names_ = [((c.get("name") or {}).get("formatted_name")) for c in m.get("contacts") or []]
        phones = [p.get("phone") for c in m.get("contacts") or [] for p in c.get("phones") or []]
        return InboundMessage(
            kind="contacts", text=", ".join(filter(None, names_ + phones)), **base
        )
    if mtype == "reaction":
        return InboundMessage(kind="reaction", text=(m.get("reaction") or {}).get("emoji"), **base)
    return InboundMessage(kind="unsupported", **base)


def parse_webhook(body: dict[str, Any]) -> WebhookBatch:
    batch = WebhookBatch()
    if body.get("object") != "whatsapp_business_account":
        return batch
    for entry in body.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            batch.phone_number_id = (value.get("metadata") or {}).get("phone_number_id")
            names = {
                c.get("wa_id"): (c.get("profile") or {}).get("name")
                for c in value.get("contacts") or []
            }
            for m in value.get("messages") or []:
                if m.get("id") and m.get("from"):
                    batch.messages.append(_message(m, names))
            for s in value.get("statuses") or []:
                batch.statuses.append(
                    StatusUpdate(
                        wa_message_id=s["id"],
                        status=s.get("status", ""),
                        recipient=to_e164(s.get("recipient_id", "")),
                        timestamp=_ts(s.get("timestamp")),
                        errors=s.get("errors") or [],
                    )
                )
    return batch
