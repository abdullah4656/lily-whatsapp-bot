"""Ingest → debounce → turn → sender, with recorded Meta payloads and in-memory stores."""

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.factory import Clients
from app.clients.payment import FakePaymentClient
from app.clients.shopify import FakeShopifyClient
from app.clients.transcriber import FakeTranscriber
from app.clients.whatsapp import FakeWhatsAppClient, OutsideWindowError
from app.config import Settings
from app.main import create_app
from app.media.library import InMemoryMediaStore, MediaItem, MediaLibrary, MediaMissingError
from app.repositories.conversations import InMemoryConversationStore
from app.repositories.fake_booking import FakeBookingRepository
from app.whatsapp.ingest import IngestService
from app.whatsapp.payloads import parse_webhook
from app.whatsapp.sender import Sender
from app.wiring import build_services

SECRET = "app-secret"
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


class Recorder:
    def __init__(self):
        self.turns = []

    async def __call__(self, conversation, messages):
        self.turns.append((conversation, [m.text for m in messages]))


@pytest.fixture
def wa():
    w = FakeWhatsAppClient()
    w.inbound_media["1234567890123456"] = (b"OGG", "audio/ogg")
    w.inbound_media["2345678901234567"] = (b"JPEG", "image/jpeg")
    w.inbound_media["3456789012345678"] = (b"%PDF", "application/pdf")
    return w


@pytest.fixture
def store():
    return InMemoryConversationStore()


def ingest_with(store, wa, tmp_path, handler, transcriber=None):
    return IngestService(
        store,
        wa,
        transcriber or FakeTranscriber("أبي أحجز باكر"),
        handler,
        tmp_path,
        debounce_seconds=0.02,
    )


# ---- ingest ----------------------------------------------------------------------
async def test_text_creates_conversation_and_one_turn(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec)
    await ing.handle_batch(parse_webhook(payload("text")))
    await ing.debouncer.drain()
    ((conv, texts),) = rec.turns
    assert conv.phone == "+96550000000" and conv.customer_name == "سلوى"
    assert texts == ["السلام عليكم، أبي أحجز ستاند دفوة"]
    assert wa.read == ["wamid.HBgLOTY1NTAwMDAwMDAVAgASGBQzQUIxMjM0NTY3ODkwQUJDREVGAA=="]
    assert (await store.get(conv.id)).last_customer_msg_at is not None


async def test_typing_bubble_only_when_replies_are_automatic(store, wa, tmp_path, payload):
    for automatic, expected in ((False, 0), (True, 1)):
        wa.typing.clear()

        async def slow_turn(conv, messages):
            await asyncio.sleep(0.05)

        async def mode(automatic=automatic):
            return automatic

        ing = ingest_with(store, wa, tmp_path, slow_turn)
        ing.show_typing = mode
        ing.typing_refresh = 0.03
        data = payload("text")
        data["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = f"wamid.t{automatic}"
        await ing.handle_batch(parse_webhook(data))
        await ing.debouncer.drain()
        assert ("wamid.tTrue" in wa.typing) is automatic
        assert len(wa.typing) >= expected and (automatic or not wa.typing)
    assert wa.read[-1] == "wamid.tTrue"  # blue ticks come first, before any typing


async def test_duplicate_delivery_is_ignored(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec)
    for _ in range(3):
        await ing.handle_batch(parse_webhook(payload("text")))
    await ing.debouncer.drain()
    assert len(store.messages) == 1 and len(rec.turns) == 1


async def test_split_messages_become_one_turn(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec)
    await ing.handle_batch(parse_webhook(payload("two_messages")))
    await ing.handle_batch(parse_webhook(payload("voice")))
    await ing.debouncer.drain()
    assert len(rec.turns) == 1
    assert rec.turns[0][1] == ["أبي ضيافة موج", "يوم الخميس الياي العصر", "أبي أحجز باكر"]


async def test_voice_is_saved_and_transcribed(store, wa, tmp_path, payload):
    ing = ingest_with(store, wa, tmp_path, Recorder())
    await ing.handle_batch(parse_webhook(payload("voice")))
    (m,) = store.messages.values()
    assert m.kind == "audio" and m.text == "أبي أحجز باكر"
    assert m.local_file.endswith(".ogg")
    assert await asyncio.to_thread(Path(m.local_file).read_bytes) == b"OGG"


async def test_failed_transcription_still_starts_a_turn(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec, FakeTranscriber(fail=True))
    await ing.handle_batch(parse_webhook(payload("voice")))
    await ing.debouncer.drain()
    assert rec.turns[0][1] == [None]  # the AI will ask the customer to type it


async def test_image_while_awaiting_payment_alerts_owner(store, wa, tmp_path, payload):
    ing = ingest_with(store, wa, tmp_path, Recorder())
    await ing.handle_batch(parse_webhook(payload("image_caption")))
    assert store.alerts == []  # a normal image is just passed to the turn
    conv = next(iter(store.conversations.values()))
    await store.set_fields(conv.id, stage="awaiting_payment")
    await ing.handle_batch(parse_webhook(payload("document")))
    (alert,) = store.alerts
    assert alert["reason"] == "payment_proof_received" and alert["blocking"] is False
    assert alert["payload"]["local_file"].endswith(".pdf")


async def test_human_mode_stores_but_never_answers(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec)
    conv = await store.get_or_create("+96550000000")
    await store.set_fields(conv.id, mode="human")
    await ing.handle_batch(parse_webhook(payload("text")))
    await ing.debouncer.drain()
    assert rec.turns == [] and len(store.messages) == 1


async def test_reactions_and_stickers_do_not_start_turns(store, wa, tmp_path, payload):
    rec = Recorder()
    ing = ingest_with(store, wa, tmp_path, rec)
    await ing.handle_batch(parse_webhook(payload("reaction")))
    await ing.handle_batch(parse_webhook(payload("sticker")))
    await ing.debouncer.drain()
    assert rec.turns == [] and len(store.messages) == 2


async def test_statuses_only_move_forward(store, wa, tmp_path, payload):
    ing = ingest_with(store, wa, tmp_path, Recorder())
    conv = await store.get_or_create("+96550000000")
    await store.add_message(
        conv.id, "out", "text", text="hi", wa_message_id="wamid.fake.1", wa_status="accepted"
    )
    await ing.handle_batch(parse_webhook(payload("status_delivered")))
    assert next(iter(store.messages.values())).wa_status == "delivered"
    await store.set_status_by_wa_id("wamid.fake.1", "sent")
    assert next(iter(store.messages.values())).wa_status == "delivered"
    await ing.handle_batch(parse_webhook(payload("status_failed")))
    assert next(iter(store.messages.values())).wa_status == "failed"


async def test_recover_answers_unanswered_after_restart(store, wa, tmp_path):
    rec = Recorder()
    conv = await store.get_or_create("+96550000000")
    now = datetime.now(UTC)
    await store.add_message(
        conv.id, "in", "text", text="وينكم؟", wa_message_id="w1", created_at=now
    )
    await store.touch(conv.id, customer_at=now)
    ing = ingest_with(store, wa, tmp_path, rec)
    assert await ing.recover() == [conv.id]
    await ing.debouncer.drain()
    assert rec.turns[0][1] == ["وينكم؟"]


# ---- sender ------------------------------------------------------------------------
@pytest.fixture
def media(tmp_path, wa):
    (tmp_path / "general_prices.png").write_bytes(b"PNG")
    store = InMemoryMediaStore([MediaItem("general_prices", "general_prices.png", "image/png", "الأسعار"),
                                MediaItem("vendors_overview", "vendors_overview.jpg", "image/jpeg")])  # fmt: skip
    return MediaLibrary(store, wa, tmp_path, clock=Clock())


async def conv_in_window(store, clock, hours_ago=1):
    conv = await store.get_or_create("+96550000000")
    await store.touch(conv.id, customer_at=clock.now - timedelta(hours=hours_ago))
    return conv


async def test_send_text_inside_and_outside_window(store, wa, media):
    clock = Clock()
    sender = Sender(wa, store, media, clock)
    conv = await conv_in_window(store, clock)
    res = await sender.send_text(conv.id, "أهلاً وسهلاً")
    assert res.sent and wa.sent[-1].payload == {"text": "أهلاً وسهلاً"}
    assert res.message.wa_message_id == wa.sent[-1].wa_message_id
    assert (await store.get(conv.id)).last_bot_msg_at == clock.now

    clock.now += timedelta(hours=24)
    with pytest.raises(OutsideWindowError):
        await sender.send_text(conv.id, "late")
    t = await sender.send_template(
        conv.id, "hold_expired", {"customer_name": "سلوى", "package": "دفوة", "date": "10/12"}
    )
    assert t.sent and wa.sent[-1].kind == "template" and "سلوى" in t.message.text


async def test_draft_mode_stores_without_sending_then_owner_sends(store, wa, media):
    clock = Clock()
    sender = Sender(wa, store, media, clock)
    conv = await conv_in_window(store, clock)
    d = await sender.send_text(conv.id, "مسودة", draft=True)
    assert not d.sent and wa.sent == [] and d.message.is_draft
    assert (await store.get(conv.id)).last_bot_msg_at is None
    await sender.send_draft(d.message.id, conv.id)
    assert wa.sent[-1].payload == {"text": "مسودة"}
    assert not store.messages[d.message.id].is_draft


async def test_media_upload_is_cached_for_25_days(store, wa, media):
    clock = Clock()
    media.clock = clock
    sender = Sender(wa, store, media, clock)
    conv = await conv_in_window(store, clock)
    await sender.send_media(conv.id, "general_prices")
    await sender.send_media(conv.id, "general_prices")
    assert len(wa.uploaded) == 1
    clock.now += timedelta(days=26)
    await store.touch(conv.id, customer_at=clock.now)
    await sender.send_media(conv.id, "general_prices")
    assert len(wa.uploaded) == 2
    assert wa.sent[-1].kind == "image" and wa.sent[-1].payload["caption"] == "الأسعار"


async def test_missing_media_file_or_id(store, wa, media):
    clock = Clock()
    sender = Sender(wa, store, media, clock)
    conv = await conv_in_window(store, clock)
    with pytest.raises(MediaMissingError, match="file not found"):
        await sender.send_media(conv.id, "vendors_overview")
    with pytest.raises(MediaMissingError, match="unknown media"):
        await sender.send_media(conv.id, "nope")
    assert wa.sent == []


# ---- webhook end to end -------------------------------------------------------------
def make_app(tmp_path, wa, store, env="test", secret=SECRET, phone_id="106540352242922"):
    settings = Settings(
        _env_file=None, app_env=env, use_fake_clients=True, turn_handler="echo", media_dir=tmp_path,
        database_url="postgresql+asyncpg://nobody:x@127.0.0.1:1/none",
        whatsapp_app_secret=secret, whatsapp_verify_token="verify-me", whatsapp_phone_number_id=phone_id,
    )  # fmt: skip
    clients = Clients(
        FakeBookingRepository(),
        FakeShopifyClient(),
        FakePaymentClient(),
        wa,
        FakeTranscriber("صوت"),
    )

    def factory(s, _sf):
        return build_services(
            s, clients, conversations=store, media_store=InMemoryMediaStore(), debounce_seconds=0.02
        )

    return create_app(settings, services_factory=factory)


def post(client, body: dict, secret=SECRET, sig=None):
    raw = json.dumps(body, ensure_ascii=False).encode()
    sig = sig or "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        "/webhook/whatsapp",
        content=raw,
        headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
    )


def test_verify_endpoint(tmp_path, wa, store):
    with TestClient(make_app(tmp_path, wa, store)) as c:
        ok = c.get(
            "/webhook/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "verify-me",
                "hub.challenge": "42",
            },
        )
        assert ok.status_code == 200 and ok.text == "42"
        bad = c.get(
            "/webhook/whatsapp",
            params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"},
        )
        assert bad.status_code == 403


def test_echo_bot_end_to_end(tmp_path, wa, store, payload):
    with TestClient(make_app(tmp_path, wa, store)) as c:
        assert post(c, payload("two_messages")).status_code == 200
        c.portal.call(c.app.state.services.ingest.debouncer.drain)
    (reply,) = wa.sent
    assert reply.to == "+96550000000" and reply.kind == "text"
    assert (
        "أبي ضيافة موج" in reply.payload["text"]
        and "يوم الخميس الياي العصر" in reply.payload["text"]
    )
    assert [m.direction for m in sorted(store.messages.values(), key=lambda m: m.created_at)].count(
        "out"
    ) == 1


def test_bad_signature_and_bad_json(tmp_path, wa, store, payload):
    with TestClient(make_app(tmp_path, wa, store)) as c:
        assert post(c, payload("text"), sig="sha256=deadbeef").status_code == 401
        raw = b"not json"
        sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        r = c.post("/webhook/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig})
        assert r.status_code == 400
    assert store.messages == {}


def test_missing_secret_only_allowed_in_dev(tmp_path, wa, store, payload):
    with TestClient(make_app(tmp_path, wa, store, env="prod", secret=None)) as c:
        assert post(c, payload("text"), sig="sha256=x").status_code == 503
    with TestClient(make_app(tmp_path, wa, store, env="dev", secret=None)) as c:
        assert post(c, payload("text"), sig="sha256=x").status_code == 200


def test_other_phone_number_is_ignored(tmp_path, wa, store, payload):
    with TestClient(make_app(tmp_path, wa, store, phone_id="999")) as c:
        assert post(c, payload("text")).status_code == 200
    assert store.messages == {}


def test_unknown_conversation_for_sender(store, wa, media):
    with pytest.raises(LookupError):
        asyncio.run(Sender(wa, store, media).send_text(uuid4(), "x"))


async def test_refused_saved_image_id_is_uploaded_again(tmp_path):
    from app.clients.whatsapp import WhatsAppError

    (tmp_path / "p.jpg").write_bytes(b"JPG")
    store = InMemoryConversationStore()
    wa = FakeWhatsAppClient()
    media = MediaLibrary(
        InMemoryMediaStore([MediaItem("prices", "p.jpg", "image/jpeg", None, "WA123",
                                      datetime.now(UTC))]),
        wa, tmp_path,
    )  # fmt: skip
    sender = Sender(wa, store, media)
    conv = await store.get_or_create("+96550000000", None)
    await store.touch(conv.id, customer_at=datetime.now(UTC))
    real_send = wa.send_image

    async def picky(to, media_id, caption=None):
        if media_id == "WA123":
            raise WhatsAppError("whatsapp 400: bad image.id", 100)
        return await real_send(to, media_id, caption)

    wa.send_image = picky
    await sender.send_media(conv.id, "prices")
    (sent,) = [m for m in wa.sent if m.kind == "image"]
    assert sent.payload["media_id"] != "WA123"
    assert (await media.item("prices")).wa_media_id == sent.payload["media_id"]


async def test_reply_to_our_image_is_remembered(store, wa, tmp_path, payload):
    # Client (2026-12-16): "ابي هذا" as a reply to the Rose image means Diyafa Rose
    conv = await store.get_or_create("+96550000000", "سلوى")
    await store.add_message(conv.id, "out", "image", media_id="diyafa_rose_details",
                            wa_message_id="wamid.OUR_ROSE")  # fmt: skip
    body = payload("text")
    msg = body["entry"][0]["changes"][0]["value"]["messages"][0]
    msg["text"]["body"] = "ابي هذا"
    msg["context"] = {"from": "15551821587", "id": "wamid.OUR_ROSE"}
    ing = ingest_with(store, wa, tmp_path, Recorder())
    stored = await ing.handle_message(parse_webhook(body).messages[0])
    assert stored.reply_to == "image:diyafa_rose_details"


async def test_reply_to_a_message_the_bot_never_saw(store, wa, tmp_path, payload):
    body = payload("text")
    body["entry"][0]["changes"][0]["value"]["messages"][0]["context"] = {"id": "wamid.GONE"}
    ing = ingest_with(store, wa, tmp_path, Recorder())
    stored = await ing.handle_message(parse_webhook(body).messages[0])
    assert stored.reply_to == "unknown"
