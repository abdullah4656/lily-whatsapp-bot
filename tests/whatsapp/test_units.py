import asyncio
import hashlib
import hmac
import json

import httpx
import pytest

from app.clients.transcriber import RealTranscriber, TranscriptionError
from app.clients.whatsapp import OutsideWindowError, RealWhatsAppClient, WhatsAppError
from app.whatsapp.debounce import Debouncer
from app.whatsapp.signature import verify_signature
from app.whatsapp.templates import TEMPLATES, get_template


# ---- signature ----------------------------------------------------------------
def sign(body: bytes, secret: str = "s3cret") -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_signature():
    body = b'{"a":1}'
    assert verify_signature(body, sign(body), "s3cret")
    assert not verify_signature(body, sign(body, "other"), "s3cret")
    assert not verify_signature(body + b" ", sign(body), "s3cret")
    assert not verify_signature(body, None, "s3cret")
    assert not verify_signature(body, sign(body), "")


# ---- templates ------------------------------------------------------------------
def test_templates():
    assert set(TEMPLATES) == {
        "payment_reminder",
        "hold_expired",
        "gift_recipient_intro",
        "booking_confirmed",
        "owner_alert",
    }
    t = get_template("gift_recipient_intro")
    assert t.render_params({"sender_name": "منى", "package": "ضيافة موج"}) == ["منى", "ضيافة موج"]
    assert "واصالكم هدية" in t.draft_body  # the client's own wording
    with pytest.raises(ValueError, match="missing"):
        t.render_params({"sender_name": "منى"})
    with pytest.raises(ValueError, match="unexpected"):
        t.render_params({"sender_name": "a", "package": "b", "x": "c"})
    with pytest.raises(ValueError):
        get_template("nope")


# ---- debounce -------------------------------------------------------------------
async def test_debounce_groups_bursts_and_serialises_turns():
    calls: list[str] = []

    async def handler(key):
        calls.append(key)
        await asyncio.sleep(0.05)

    d = Debouncer(handler, delay=0.05, max_wait=1)
    for _ in range(4):
        d.touch("a")
        await asyncio.sleep(0.01)
    d.touch("b")
    await d.drain()
    assert sorted(calls) == ["a", "b"]


async def test_debounce_max_wait_caps_a_constant_stream():
    calls = []

    async def handler(key):
        calls.append(asyncio.get_running_loop().time())

    d = Debouncer(handler, delay=0.05, max_wait=0.12)
    start = asyncio.get_running_loop().time()
    for _ in range(10):  # a message every 30 ms for 300 ms
        d.touch("a")
        await asyncio.sleep(0.03)
    await d.drain()
    assert calls and calls[0] - start < 0.25


async def test_debounce_survives_handler_errors():
    seen = []

    async def handler(key):
        seen.append(key)
        raise RuntimeError("boom")

    d = Debouncer(handler, delay=0.01)
    d.touch("a")
    await d.drain()
    d.touch("a")
    await d.drain()
    assert seen == ["a", "a"]


# ---- real WhatsApp client over a mocked Graph API -----------------------------------
def wa_client(handler):
    return RealWhatsAppClient(
        "TOKEN", "PHONEID", "v24.0", transport=httpx.MockTransport(handler), retry_delay=0
    )


async def test_send_text_and_template_payloads():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.url.path, req.headers["Authorization"], json.loads(req.content)))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(seen)}"}]})

    c = wa_client(handler)
    assert await c.send_text("+96550000000", "هلا") == "wamid.1"
    await c.send_template("+96550000000", "booking_confirmed", "ar", ["سلوى", "دفوة"])
    await c.send_image("+96550000000", "MEDIA1", "caption")
    await c.aclose()
    path, auth, body = seen[0]
    assert path == "/v24.0/PHONEID/messages" and auth == "Bearer TOKEN"
    assert body == {"messaging_product": "whatsapp", "recipient_type": "individual", "to": "96550000000",
                    "type": "text", "text": {"body": "هلا", "preview_url": False}}  # fmt: skip
    assert seen[1][2]["template"] == {
        "name": "booking_confirmed", "language": {"code": "ar"},
        "components": [{"type": "body", "parameters": [{"type": "text", "text": "سلوى"}, {"type": "text", "text": "دفوة"}]}],
    }  # fmt: skip
    assert seen[2][2]["image"] == {"id": "MEDIA1", "caption": "caption"}


async def test_outside_window_error_is_not_retried():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(
            400, json={"error": {"code": 131047, "message": "Re-engagement message"}}
        )

    c = wa_client(handler)
    with pytest.raises(OutsideWindowError):
        await c.send_text("+96550000000", "x")
    assert len(calls) == 1


async def test_server_errors_are_retried_then_raise():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(500, json={"error": {"message": "oops"}})

    with pytest.raises(WhatsAppError):
        await wa_client(handler).send_text("+965", "x")
    assert len(calls) == 3


async def test_upload_download_mark_read():
    def handler(req: httpx.Request):
        if req.url.path.endswith("/media"):
            assert b"multipart/form-data" in req.headers["content-type"].encode()
            return httpx.Response(200, json={"id": "UP1"})
        if req.url.path == "/v24.0/MID":
            return httpx.Response(
                200, json={"url": "https://lookaside.example/file", "mime_type": "audio/ogg"}
            )
        if req.url.host == "lookaside.example":
            assert req.headers["Authorization"] == "Bearer TOKEN"
            return httpx.Response(200, content=b"OGGDATA")
        body = json.loads(req.content)
        assert body == {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.in"}
        return httpx.Response(200, json={"success": True})

    c = wa_client(handler)
    assert await c.upload_media(b"img", "image/jpeg", "a.jpg") == "UP1"
    assert await c.download_media("MID") == (b"OGGDATA", "audio/ogg")
    await c.mark_read("wamid.in")


async def test_typing_indicator_body():
    def handler(req: httpx.Request):
        assert json.loads(req.content) == {
            "messaging_product": "whatsapp", "status": "read", "message_id": "wamid.in",
            "typing_indicator": {"type": "text"},
        }  # fmt: skip
        return httpx.Response(200, json={"success": True})

    await wa_client(handler).mark_read("wamid.in", typing=True)


# ---- real transcriber over a mocked endpoint ------------------------------------------
async def test_transcriber():
    def handler(req: httpx.Request):
        assert req.url.path == "/openai/v1/audio/transcriptions"
        body = req.content
        assert (
            b'name="model"' in body
            and b"whisper-large-v3" in body
            and b'filename="voice.ogg"' in body
        )
        return httpx.Response(200, json={"text": " أبي أحجز باكر "})

    t = RealTranscriber("KEY", "https://api.groq.com/openai/v1", "whisper-large-v3",
                        transport=httpx.MockTransport(handler), retry_delay=0)  # fmt: skip
    assert await t.transcribe(b"OGG", "audio/ogg; codecs=opus") == "أبي أحجز باكر"


async def test_transcriber_failure():
    t = RealTranscriber(
        "KEY",
        transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")),
        retry_delay=0,
    )
    with pytest.raises(TranscriptionError, match="401"):
        await t.transcribe(b"x", "audio/ogg")
