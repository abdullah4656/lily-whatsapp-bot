from datetime import timedelta

import pytest

from app.ai.orchestrator import (
    UNSENT_DRAFT,
    ModelError,
    detect_language,
    history_to_messages,
    load_system,
)
from app.ai.tools import DEFERRAL, TOOLS
from app.domain.enums import EscalationReason
from app.repositories.conversations import StoredMessage

from .conftest import DAFWA_FIELDS, all_tool_results, last_tool_results, make_harness, text, tool

GREETING = "أهلاً وسهلاً حياكم الله ✨\nعلى أي باكج حابين ندزلكم التفاصيل؟"


# ---- prompt and request shape ----------------------------------------------------------
def test_system_prompt_is_cached_and_clean():
    system = load_system()
    assert system[-1]["cache_control"] == {"type": "ephemeral"}
    prompt, knowledge = system[0]["text"], system[1]["text"]
    for section in ("role", "core_behaviour", "hard_rules", "tool_rules", "images",
                    "booking_flow", "timing", "gifts", "escalation", "language"):  # fmt: skip
        assert f"<{section}>" in prompt and f"</{section}>" in prompt
    assert knowledge.startswith("<knowledge>")
    full = "".join(b["text"] for b in system)
    # No prices (they come live from Shopify), no media tags, no old windows (spec §7 "Remove")
    import re

    assert not re.search(r"\d+\s*(?:KWD|دك)", full)
    assert "Python" in prompt  # only in the rule that forbids the word
    assert "[SEND_MEDIA:" not in full and "6 to 8 AM" not in full and "2 to 6 PM" not in full
    assert "نعتذر منكم والله، أسعارنا ثابتة 💜" in knowledge
    # Client (2026-12-16): Dafwa drinks are fixed, one escalation phrase, no old phrases
    assert "كرك، سبانش لاتيه، كاسترد، هوت شوكليت" in knowledge
    assert "دقايق أتأكد لكم من المسؤولة وأرد لكم خبر 💜" in prompt
    assert "ثواني أراجع المسؤول" not in full and "كابتشينو" not in knowledge


async def test_greeting_sends_text_then_image(h):
    h.model.add([tool("send_media", {"media_id": "general_prices"})], [text(GREETING)])
    out = await h.customer("السلام عليكم، أبي أحجز")
    assert out.text == GREETING and out.media == ["general_prices"] and not out.drafted
    assert [s.kind for s in h.sent()] == ["text", "image"]
    assert h.sent()[0].payload["text"] == GREETING

    first = h.model.requests[0]
    assert first["tools"] == TOOLS and first["config"].model == "claude-sonnet-5-5"
    assert first["config"].effort == "low"
    msgs = first["messages"]
    assert msgs[0] == {"role": "user", "content": "السلام عليكم، أبي أحجز"}
    assert msgs[-1]["role"] == "system" and "<turn_context>" in msgs[-1]["content"]
    assert "now: 2026-12-04" in msgs[-1]["content"]
    # the model call and the tool call are logged
    assert [e.tool for e in h.tool_logs.entries] == ["model", "send_media", "model"]


async def test_draft_mode_stores_and_does_not_send(tmp_path):
    h = make_harness(tmp_path, bot_mode="draft")
    h.model.add([tool("send_media", {"media_id": "general_prices"})], [text(GREETING)])
    out = await h.customer("هلا")
    assert out.drafted and h.sent() == []
    conv = await h.conversation()
    drafts = [m for m in await h.store.recent_messages(conv.id, 10) if m.is_draft]
    assert [m.kind for m in drafts] == ["text", "image"]
    # a restart (recover) must not draft the same answer again
    assert await h.orch.handle_turn(conv.id) is None
    # the next customer message sees the draft, marked as not received by the customer
    h.model.add([text("تمام 💜")])
    await h.customer("شكراً")
    msgs = h.model.requests[-1]["messages"]
    assert msgs[1]["role"] == "assistant" and GREETING in msgs[1]["content"]
    assert msgs[1]["content"].startswith(UNSENT_DRAFT)


async def test_human_mode_is_silent(h):
    conv = await h.conversation()
    await h.store.set_fields(conv.id, mode="human")
    assert await h.customer("هلا") is None and h.model.requests == []


# ---- guard ---------------------------------------------------------------------------
async def test_guard_retry_drops_the_bad_reply(h):
    h.model.add([text("سعر ستاند نسيم 99 دك")], [text("أبشروا، هذي التفاصيل 💜")])
    out = await h.customer("كم سعر ستاند نسيم؟")
    assert out.text == "أبشروا، هذي التفاصيل 💜"
    assert len(out.guard_problems) == 1 and out.guard_problems[0][0].startswith("money")
    retry = h.model.requests[1]["messages"]
    assert retry[-1]["role"] == "system" and "NOT sent" in retry[-1]["content"]
    assert "<turn_context>" in retry[-1]["content"]  # merged, not two system messages in a row
    assert all("99 دك" not in str(m["content"]) for m in retry)


async def test_guard_accepts_amounts_from_tools(h):
    def reply(messages):
        price = last_tool_results(messages)[0]["price"]
        return [text(f"ستاند نسيم سعره {price} دك ✨")]

    h.model.add([tool("get_package_info", {"package": "stand_naseem"})], reply)
    out = await h.customer("كم سعر ستاند نسيم؟")
    assert out.text == "ستاند نسيم سعره 38 دك ✨" and out.guard_problems == []


async def test_guard_second_failure_escalates_technical(h):
    h.model.add([text("I am a bot")], [text("still a bot")])
    out = await h.customer("hello")
    assert out.text == DEFERRAL["en"]  # the customer wrote English
    conv = await h.conversation()
    assert conv.mode == "waiting_owner" and conv.language == "en"
    assert [a["reason"] for a in h.store.alerts] == ["technical"]


async def test_guard_second_failure_while_waiting_sends_nothing(h):
    conv = await h.conversation()
    await h.store.set_fields(conv.id, mode="waiting_owner")
    h.model.add([text("تم تأكيد الحجز")], [text("تم تأكيد الحجز")])
    out = await h.customer("شصار؟")
    assert out.text is None and h.sent() == []


# ---- escalation ----------------------------------------------------------------------
async def test_missed_escalation_is_raised_anyway(h):
    h.model.add(
        [
            tool(
                "check_availability",
                {"package": "lily_cake", "date": "2026-12-05", "slot": "morning"},
            )
        ],  # fmt: skip
        [text(DEFERRAL["general"])],
    )
    out = await h.customer("أبي ليلي كيك باكر الصبح")
    assert out.text == DEFERRAL["general"] and out.escalations == ["under_24h"]
    [alert] = h.store.alerts
    assert alert["reason"] == "under_24h" and alert["blocking"]
    assert (await h.conversation()).mode == "waiting_owner"


async def test_escalation_by_the_model_is_not_duplicated(h):
    h.model.add(
        [tool("get_delivery_fee", {"area": "مزرعة بالعبدلي"})],
        [tool("escalate_to_owner", {"reason": "unknown_area", "summary": "مزرعة بالعبدلي"})],
        [text(DEFERRAL["general"])],
    )
    out = await h.customer("الحفلة بمزرعة بالعبدلي")
    assert out.escalations == ["unknown_area"] and len(h.store.alerts) == 1


async def test_waiting_mode_context_and_disabled_tools(h):
    conv = await h.conversation()
    await h.store.create_alert(conv.id, EscalationReason.UNDER_24H, "ضيافة موج باكر")
    await h.store.set_fields(conv.id, mode="waiting_owner")
    h.model.add(
        [
            tool(
                "check_availability",
                {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"},
            )
        ],  # fmt: skip
        [text("ستاند دفوة فيه 20 كوب ✨")],
    )
    out = await h.customer("كم كوب بستاند دفوة؟")
    ctx = h.model.requests[0]["messages"][-1]["content"]
    assert "WAITING FOR THE OWNER" in ctx and "waiting_on_owner: under_24h" in ctx
    assert last_tool_results(h.model.requests[1]["messages"]) == [
        {"error": "not_available_while_waiting_for_owner"}
    ]
    assert out.text == "ستاند دفوة فيه 20 كوب ✨"


# ---- full booking --------------------------------------------------------------------
async def test_happy_path_to_payment(h):
    def bill(messages):
        quote = next(o for o in all_tool_results(messages) if "text" in o)
        return [
            text(quote["text"] + "\n\nحابين ندزلكم رابط الدفع أو حابين تدفعون من خلال خدمة ديمه؟")
        ]

    h.model.add(
        [
            tool(
                "check_availability",
                {"package": "stand_dafwa", "date": "2026-12-20", "slot": "evening"},
            ),
            tool("save_booking_details", {"fields": DAFWA_FIELDS}),
        ],  # fmt: skip
        [tool("build_quote"), tool("send_media", {"media_id": "booking_policy"})],
        bill,
    )
    out = await h.customer("ستاند دفوة يوم 20 العصر، سلوى، السالمية ق5 ش12 م7 أرضي، موكا وكرك، "
                           "عبارة مبروك التخرج، الساعة 4، ما في ملاحظات")  # fmt: skip
    assert out.guard_problems == [] and "الإجمالي: 41 دك" in out.text
    assert out.media == ["booking_policy"]
    assert (await h.conversation()).stage == "quoted"

    h.model.add(
        [tool("submit_for_payment", {"payment_method": "link"})],
        lambda m: [text(last_tool_results(m)[0]["say"])],
    )
    out = await h.customer("رابط")
    conv = await h.conversation()
    assert conv.stage == "awaiting_payment" and conv.mode == "bot"
    assert "الموعد محجوز لكم مؤقتاً" in out.text
    assert [a["reason"] for a in h.store.alerts] == ["booking_ready_for_payment"]
    assert len(h.booking.holds) == 1


# ---- limits and failures -----------------------------------------------------------------
async def test_tool_call_limit(h):
    for _ in range(9):
        h.model.add([tool("get_current_datetime")])
    h.model.add([text("تمام")])
    out = await h.customer("كم التاريخ؟")
    assert out.text == "تمام" and len(out.tool_calls) == 9
    assert last_tool_results(h.model.requests[9]["messages"])[0]["error"].startswith("tool_limit")
    assert h.model.requests[8]["tool_choice"] == {"type": "none"}
    assert [e.tool for e in h.tool_logs.entries].count("get_current_datetime") == 8


async def test_model_failure_sends_nothing_and_alerts(h):
    h.model.add(ModelError("anthropic: APIConnectionError"))
    out = await h.customer("هلا")
    assert out.error and h.sent() == []
    assert [a["reason"] for a in h.store.alerts] == ["technical"]


async def test_outside_window_reply_is_not_sent(h):
    h.model.add([text("هلا 💜")])
    conv = await h.conversation()
    await h.store.add_message(conv.id, "in", "text", text="هلا", created_at=h.clock.now)
    await h.store.touch(conv.id, customer_at=h.clock.now)
    h.clock.now += timedelta(hours=25)
    out = await h.orch.handle_turn(conv.id)
    assert out.text is None and h.sent() == []


# ---- helpers ---------------------------------------------------------------------------
def _m(direction, kind="text", text=None, media_id=None):
    import uuid

    return StoredMessage(uuid.uuid4(), uuid.uuid4(), direction, kind, text, media_id)


def test_history_to_messages():
    msgs = history_to_messages([
        _m("out", text="old bot message"),
        _m("in", text="هلا"), _m("in", "audio", "ابي ستاند"), _m("in", "audio"),
        _m("out", text="أهلاً"), _m("out", "image", media_id="general_prices"),
        _m("in", "image"), _m("in", "reaction", "👍"),
    ])  # fmt: skip
    assert msgs == [
        {"role": "user", "content": "هلا\n[voice note] ابي ستاند\n"
                                    "[voice note that could not be transcribed]"},
        {"role": "assistant", "content": "أهلاً\n[image sent: general_prices]"},
        {"role": "user", "content": "[image]\n👍"},
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("texts", "current", "expected"),
    [(["Hi, how much is it?"], "ar", "en"), (["هلا والله"], "en", "ar"),
     (["ok"], "ar", "ar"), (["👍"], "en", "en"), (["أبي Dafwa stand"], "ar", "ar"),
     (["bot.lilyserve.com/inbox"], "ar", "ar"), (["https://lilyserve.com/x"], "ar", "ar"),
     (["see www.example.com please"], "ar", "en"), (["fsdc", "dscx"], "ar", "ar"),
     (["abi a7jz bukra"], "ar", "ar"), (["Done"], "ar", "en"), (["wrefd"], "en", "en")],
)  # fmt: skip
def test_detect_language(texts, current, expected):
    assert detect_language(texts, current) == expected


def test_reply_quotes_are_shown_to_the_model():
    from dataclasses import replace

    rose = replace(_m("in", text="ابي هذا"), reply_to="image:diyafa_rose_details")
    quoted = replace(_m("in", text="إي"), reply_to="text:ours:حابين تحجزون؟")
    msgs = history_to_messages([rose, quoted])
    assert msgs[0]["content"] == (
        "[replying to the image you sent: diyafa_rose_details] ابي هذا\n"
        "[replying to your message: «حابين تحجزون؟»] إي"
    )


async def test_new_customer_pictures_go_to_the_model(tmp_path):
    from dataclasses import replace

    from app.ai.orchestrator import attach_new_images

    old = tmp_path / "old.jpg"
    old.write_bytes(b"OLD")
    new = tmp_path / "new.jpg"
    new.write_bytes(b"NEW")
    doc = tmp_path / "x.pdf"
    doc.write_bytes(b"%PDF")
    history = [
        replace(_m("in", "image"), local_file=str(old)),
        _m("out", text="هلا"),
        replace(_m("in", "image", "ابي هذا"), local_file=str(new)),
        replace(_m("in", "document"), local_file=str(doc)),
    ]
    msgs = history_to_messages(history)
    assert await attach_new_images(msgs, history) == 1  # only the picture after our reply
    blocks = msgs[-1]["content"]
    assert blocks[0]["source"]["data"] == "TkVX"  # base64 of b"NEW"
    assert blocks[0]["source"]["media_type"] == "image/jpeg"
    assert blocks[-1]["type"] == "text" and "ابي هذا" in blocks[-1]["text"]


async def test_missing_or_huge_pictures_are_skipped(tmp_path):
    from dataclasses import replace

    from app.ai.orchestrator import MAX_IMAGE_BYTES, attach_new_images

    big = tmp_path / "big.jpg"
    big.write_bytes(b"0" * (MAX_IMAGE_BYTES + 1))
    history = [replace(_m("in", "image"), local_file=str(big)),
               replace(_m("in", "image"), local_file=str(tmp_path / "gone.jpg"))]  # fmt: skip
    msgs = history_to_messages(history)
    assert await attach_new_images(msgs, history) == 0
    assert isinstance(msgs[-1]["content"], str)
