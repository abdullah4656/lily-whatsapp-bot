"""Owner API for the AI Inbox (spec §9, §14.11). Called only through the Node proxy
(`/api/bot/*` → `/owner/*`) with the header X-Internal-Key: BOT_INTERNAL_KEY.
The proxy may pass the admin's name in X-Owner-Name (stored as resolved_by / created_by)."""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.owner.service import OwnerError, OwnerService


def check_key(request: Request, x_internal_key: Annotated[str | None, Header()] = None) -> None:
    settings = request.app.state.settings
    expected = settings.bot_internal_key.get_secret_value() if settings.bot_internal_key else ""
    if not expected:
        if settings.app_env == "dev":
            return  # local development without a key
        raise HTTPException(503, "BOT_INTERNAL_KEY is not configured")
    if not x_internal_key or not hmac.compare_digest(x_internal_key, expected):
        raise HTTPException(401, "invalid internal key")


# The actions are defined once on `api`; they are served twice:
#   /owner/*      with X-Internal-Key (server to server; the actor comes from X-Owner-Name)
#   /inbox/api/*  with the Inbox login session (app/inbox; the actor is the logged-in user)
api = APIRouter()


def svc(request: Request) -> OwnerService:
    return request.app.state.services.owner


def actor(request: Request, x_owner_name: Annotated[str | None, Header()] = None) -> str:
    return getattr(request.state, "actor", None) or (x_owner_name or "owner")[:60]


Svc = Annotated[OwnerService, Depends(svc)]
Who = Annotated[str, Depends(actor)]


class NoteBody(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


class TextBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class DraftBody(BaseModel):
    text: str | None = Field(default=None, max_length=4000)  # edited text, optional


class LinkBody(BaseModel):
    url: str = Field(min_length=10, max_length=2000)


class FeedbackBody(BaseModel):
    rating: Literal[-1, 1]
    note: str | None = Field(default=None, max_length=1000)


async def _call(coro) -> Any:
    try:
        return jsonable_encoder(await coro)
    except OwnerError as exc:
        raise HTTPException(exc.status, exc.message) from exc


# ---- reads -----------------------------------------------------------------------
@api.get("/alerts")
async def list_alerts(s: Svc, status: str | None = "open"):
    return await _call(s.alerts(None if status == "all" else status))


@api.get("/conversations")
async def list_conversations(s: Svc, mode: str | None = None, limit: int = 50):
    return await _call(s.conversations(mode, min(max(limit, 1), 200)))


@api.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: UUID, s: Svc):
    return await _call(s.conversation(conversation_id))


@api.get("/holds")
async def list_holds(s: Svc):
    return await _call(s.holds())


@api.get("/rules")
async def list_rules(s: Svc):
    return await _call(s.rules())


class RuleBody(BaseModel):
    kind: str = Field(max_length=30)
    value: dict[str, Any] | None = None
    ends_at: datetime | None = None


@api.post("/rules")
async def add_rule(body: RuleBody, s: Svc, who: Who):
    return await _call(s.add_rule(body.kind, body.value, body.ends_at, who))


@api.post("/rules/{rule_id}/cancel")
async def cancel_rule(rule_id: UUID, s: Svc, who: Who):
    return await _call(s.cancel_rule(rule_id, who))


@api.get("/drafts")
async def list_drafts(s: Svc):
    return await _call(s.drafts())


# ---- alerts ----------------------------------------------------------------------
@api.post("/alerts/{alert_id}/approve")
async def approve(alert_id: UUID, body: NoteBody, s: Svc, who: Who):
    return await _call(s.approve(alert_id, body.note, who))


@api.post("/alerts/{alert_id}/reject")
async def reject(alert_id: UUID, body: NoteBody, s: Svc, who: Who):
    return await _call(s.reject(alert_id, body.note, who))


@api.post("/alerts/{alert_id}/resolve")
async def resolve(alert_id: UUID, body: NoteBody, s: Svc, who: Who):
    return await _call(s.resolve(alert_id, body.note, who))


# ---- conversations ---------------------------------------------------------------
@api.post("/conversations/{conversation_id}/takeover")
async def takeover(conversation_id: UUID, s: Svc):
    return await _call(s.takeover(conversation_id))


@api.post("/conversations/{conversation_id}/handback")
async def handback(conversation_id: UUID, body: NoteBody, s: Svc):
    return await _call(s.handback(conversation_id, body.note))


@api.post("/conversations/{conversation_id}/messages")
async def send_message(conversation_id: UUID, body: TextBody, s: Svc):
    return await _call(s.send_message(conversation_id, body.text))


@api.post("/conversations/{conversation_id}/payment-link")
async def payment_link(conversation_id: UUID, body: LinkBody, s: Svc):
    return await _call(s.send_payment_link(conversation_id, body.url))


@api.post("/conversations/{conversation_id}/deema-confirm")
async def deema_confirm(conversation_id: UUID, body: NoteBody, s: Svc, who: Who):
    return await _call(s.confirm_deema(conversation_id, body.note, who))


@api.post("/conversations/{conversation_id}/drafts/approve-all")
async def approve_all(conversation_id: UUID, s: Svc):
    return await _call(s.approve_all_drafts(conversation_id))


# ---- messages --------------------------------------------------------------------
@api.post("/messages/{message_id}/approve")
async def approve_draft(message_id: UUID, body: DraftBody, s: Svc):
    return await _call(s.approve_draft(message_id, body.text))


@api.post("/messages/{message_id}/discard")
async def discard_draft(message_id: UUID, s: Svc):
    return await _call(s.discard_draft(message_id))


@api.post("/messages/{message_id}/feedback")
async def feedback(message_id: UUID, body: FeedbackBody, s: Svc, who: Who):
    return await _call(s.feedback(message_id, body.rating, body.note, who))


# ---- Inbox extras ----------------------------------------------------------------
@api.get("/snapshot")
async def snapshot(s: Svc):
    return await _call(s.snapshot())


@api.get("/stats")
async def stats(s: Svc):
    return await _call(s.stats())


@api.get("/settings")
async def get_settings(s: Svc):
    return await _call(s.settings_view())


class SettingBody(BaseModel):
    key: str = Field(max_length=40)
    value: Any = None


@api.post("/settings")
async def set_setting(body: SettingBody, s: Svc, who: Who):
    return await _call(s.set_setting(body.key, body.value, who))


@api.get("/messages/{message_id}/file")
async def message_file(message_id: UUID, s: Svc):
    try:
        path, kind = await s.media_file(message_id)
    except OwnerError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return FileResponse(path, headers={"Cache-Control": "private, max-age=300",
                                       "X-Content-Type-Options": "nosniff"})  # fmt: skip


router = APIRouter(prefix="/owner", tags=["owner"], dependencies=[Depends(check_key)])
router.include_router(api)
