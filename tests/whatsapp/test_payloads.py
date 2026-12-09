from app.whatsapp.payloads import parse_webhook, to_e164


def test_text(payload):
    b = parse_webhook(payload("text"))
    assert b.phone_number_id == "106540352242922"
    (m,) = b.messages
    assert m.kind == "text" and m.text == "السلام عليكم، أبي أحجز ستاند دفوة"
    assert m.phone == "+96550000000" and m.profile_name == "سلوى"
    assert m.starts_turn and m.timestamp.year >= 2025


def test_voice(payload):
    (m,) = parse_webhook(payload("voice")).messages
    assert m.kind == "audio" and m.is_voice and m.media_id == "1234567890123456"
    assert m.mime.startswith("audio/ogg")


def test_image_and_document(payload):
    (img,) = parse_webhook(payload("image_caption")).messages
    assert img.kind == "image" and img.text == "هذا إشعار ديمه" and img.media_id
    (doc,) = parse_webhook(payload("document")).messages
    assert doc.kind == "document" and doc.filename == "receipt.pdf"


def test_buttons_location_reaction_sticker_unsupported(payload):
    (btn,) = parse_webhook(payload("button_reply")).messages
    assert (
        btn.kind == "interactive" and btn.text == "نعم أكمل الحجز" and btn.reply_to == "wamid.prev"
    )
    (tb,) = parse_webhook(payload("template_button")).messages
    assert tb.kind == "interactive" and tb.text == "أبي رابط الدفع"
    (loc,) = parse_webhook(payload("location")).messages
    assert loc.kind == "location" and "Salmiya" in loc.text and "29.3326" in loc.text
    (r,) = parse_webhook(payload("reaction")).messages
    assert r.kind == "reaction" and not r.starts_turn
    (st,) = parse_webhook(payload("sticker")).messages
    assert st.kind == "sticker" and not st.starts_turn
    (u,) = parse_webhook(payload("unsupported")).messages
    assert u.kind == "unsupported" and u.starts_turn


def test_batch_and_statuses(payload):
    assert [m.text for m in parse_webhook(payload("two_messages")).messages] == [
        "أبي ضيافة موج",
        "يوم الخميس الياي العصر",
    ]
    (s,) = parse_webhook(payload("status_failed")).statuses
    assert s.status == "failed" and s.errors[0]["code"] == 131047


def test_other_objects_are_ignored():
    assert parse_webhook({"object": "page", "entry": []}).messages == []


def test_e164():
    assert to_e164("96550000000") == "+96550000000"
