"""GET/POST /webhook/whatsapp (spec §6, §14.10).

GET: Meta's subscription check (hub.verify_token). POST: signature check, parse, answer 200
fast, then process in the background.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response
from fastapi.responses import PlainTextResponse

from app.logging import log
from app.whatsapp.payloads import parse_webhook
from app.whatsapp.signature import verify_signature

router = APIRouter()


@router.get("/webhook/whatsapp")
async def verify(
    request: Request,
    mode: str | None = Query(None, alias="hub.mode"),
    token: str | None = Query(None, alias="hub.verify_token"),
    challenge: str | None = Query(None, alias="hub.challenge"),
) -> Response:
    expected = request.app.state.settings.whatsapp_verify_token
    if mode == "subscribe" and expected and token == expected.get_secret_value() and challenge:
        return PlainTextResponse(challenge)
    return PlainTextResponse("forbidden", status_code=403)


@router.post("/webhook/whatsapp")
async def receive(request: Request, background: BackgroundTasks) -> Response:
    settings = request.app.state.settings
    raw = await request.body()
    secret = settings.whatsapp_app_secret.get_secret_value() if settings.whatsapp_app_secret else ""
    if secret:
        if not verify_signature(raw, request.headers.get("X-Hub-Signature-256"), secret):
            log.warning("webhook_bad_signature")
            return PlainTextResponse("invalid signature", status_code=401)
    elif settings.app_env != "dev":
        log.error("webhook_no_app_secret")
        return PlainTextResponse("not configured", status_code=503)

    try:
        body = json.loads(raw)
    except ValueError:
        return PlainTextResponse("invalid json", status_code=400)

    batch = parse_webhook(body)
    expected_phone = settings.whatsapp_phone_number_id
    if expected_phone and batch.phone_number_id and batch.phone_number_id != expected_phone:
        log.warning("webhook_other_phone_number", phone_number_id=batch.phone_number_id)
        return PlainTextResponse("ok")
    if batch.messages or batch.statuses:
        background.add_task(request.app.state.services.ingest.handle_batch, batch)
    return PlainTextResponse("ok")
