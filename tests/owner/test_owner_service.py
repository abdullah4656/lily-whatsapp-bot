import uuid
from datetime import date, timedelta

import pytest

from app.ai.tools import ToolExecutor
from app.domain.enums import EscalationReason, Slot
from app.owner.service import OwnerError
from app.repositories.fake_booking import FakeBooking
from tests.ai.conftest import DAFWA_FIELDS, text, tool

R = EscalationReason


async def waiting(o, reason=R.UNDER_24H, summary="ضيافة موج باكر"):
    """A customer wrote; the bot escalated a blocking reason (mode waiting_owner)."""
    conv = await o.conv()
    await o.h.store.add_message(conv.id, "in", "text", text="أبي ضيافة موج باكر",
                                created_at=o.h.clock.now)  # fmt: skip
    await o.recent_customer_message()
    alert_id = await o.h.store.create_alert(conv.id, reason, summary)
    if reason.is_blocking:
        await o.h.store.set_fields(conv.id, mode="waiting_owner")
    return conv, alert_id


# ---- approve / reject / resolve ----------------------------------------------------------
async def test_approve_returns_to_the_bot_with_the_note(o):
    conv, alert_id = await waiting(o)
    o.h.model.add([text("أبشروا 💜 المسؤول وافق، نكمل الحجز؟")])
    out = await o.owner.approve(alert_id, "تمام نقدر نوصل الساعة 7", "wafaa")
    await o.owner.drain()

    assert out["status"] == "approved" and out["mode"] == "bot"
    a = await o.h.store.get_alert(alert_id)
    assert (a.status, a.owner_note, a.resolved_by) == (
        "approved",
        "تمام نقدر نوصل الساعة 7",
        "wafaa",
    )
    [(cid, update)] = o.followups
    assert cid == conv.id and "APPROVED" in update and "تمام نقدر نوصل الساعة 7" in update
    # the bot wrote to the customer: team update as the last user message, then the context
    msgs = o.h.model.requests[0]["messages"]
    assert "<team_update>" in msgs[-2]["content"] and msgs[-1]["role"] == "system"
    assert "owner_note (under_24h, approved): تمام نقدر نوصل الساعة 7" in msgs[-1]["content"]
    assert o.h.sent()[-1].payload["text"] == "أبشروا 💜 المسؤول وافق، نكمل الحجز؟"


async def test_other_blocking_alert_keeps_waiting(o):
    conv, first = await waiting(o)
    await o.h.store.create_alert(conv.id, R.HOSTESS_REQUEST, "عاملة")
    out = await o.owner.approve(first, None, "owner")
    await o.owner.drain()
    assert out["mode"] == "waiting_owner" and o.followups == []


async def test_reject_tells_the_bot(o):
    conv, alert_id = await waiting(o, R.OUTSIDE_WINDOW_TIME, "11 الصبح")
    o.h.model.add([text("تمنينا والله نخدمكم 🙏 الوقت ما يناسب، تبون ضمن الفترة؟")])
    out = await o.owner.reject(alert_id, "ما نقدر 11", "owner")
    await o.owner.drain()
    assert out["status"] == "rejected" and "DECLINED" in o.followups[0][1]


async def test_resolve_non_blocking_does_not_message(o):
    conv, alert_id = await waiting(o, R.BOOKING_READY_FOR_PAYMENT, "جاهز")
    out = await o.owner.resolve(alert_id, "تم", "owner")
    await o.owner.drain()
    assert out["status"] == "resolved" and o.followups == [] and o.h.model.requests == []
    assert (await o.conv()).mode == "bot"


async def test_alert_errors(o):
    conv, alert_id = await waiting(o)
    await o.owner.resolve(alert_id, None, "owner")
    with pytest.raises(OwnerError) as e:
        await o.owner.approve(alert_id, None, "owner")
    assert e.value.status == 409
    with pytest.raises(OwnerError) as e:
        await o.owner.approve(uuid.uuid4(), None, "owner")
    assert e.value.status == 404


async def test_human_mode_is_never_changed_by_an_answer(o):
    conv, alert_id = await waiting(o)
    await o.owner.takeover(conv.id)
    out = await o.owner.approve(alert_id, None, "owner")
    await o.owner.drain()
    assert out["mode"] == "human" and o.followups == []


# ---- period full: override hold --------------------------------------------------------
async def test_approve_period_full_holds_over_capacity(o):
    day = date(2026, 12, 20)
    o.h.booking.bookings += [FakeBooking("product-8811192189125", day, Slot.EVENING),
                             FakeBooking("new-product", day, Slot.EVENING)]  # fmt: skip
    conv, alert_id = await waiting(o, R.PERIOD_FULL, "ضيافة الورد 20/12 مساء")
    await o.h.store.set_fields(conv.id, booking_draft={"package": "diyafa_rose",
                                                       "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    o.h.model.add([text("أبشروا 💜 الإدارة وافقت ومسكنا لكم الموعد مؤقتاً")])
    out = await o.owner.approve(alert_id, None, "owner")
    await o.owner.drain()
    assert out["hold"]["status"] == "held"
    [hold] = o.h.booking.holds.values()
    assert hold.capacity_override
    assert (await o.conv()).active_hold_id == hold.id
    assert "owner override" in o.followups[0][1]


async def test_period_full_needs_a_slot_in_the_draft(o):
    conv, alert_id = await waiting(o, R.PERIOD_FULL, "x")
    with pytest.raises(OwnerError) as e:
        await o.owner.approve(alert_id, None, "owner")
    assert e.value.status == 409 and (await o.h.store.get_alert(alert_id)).status == "open"


# ---- gifts (§14.8) -----------------------------------------------------------------------
GIFT = {"package": "lily_cake", "is_gift": True, "gift_case": 3, "sender_name": "سارة",
        "recipient_name": "نوف", "recipient_phone": "+96599887766"}  # fmt: skip


async def test_gift_approval_contacts_the_recipient_with_the_template(o):
    conv, alert_id = await waiting(o, R.GIFT_ORDER, "طلب هدية")
    await o.h.store.set_fields(conv.id, booking_draft=GIFT)
    o.h.model.add([text("أبشروا 💜 تواصلنا مع نوف")])
    out = await o.owner.approve(alert_id, None, "owner")
    await o.owner.drain()

    tpl = next(s for s in o.h.sent() if s.kind == "template")
    assert tpl.to == "+96599887766" and tpl.payload["name"] == "gift_recipient_intro"
    assert tpl.payload["params"] == ["سارة", "ضيافة ليلي كيك"]
    recipient = await o.h.store.get(uuid.UUID(out["gift"]["recipient_conversation_id"]))
    assert recipient.role == "gift_recipient" and recipient.linked_conversation_id == conv.id
    assert recipient.booking_draft["gift_from"]["gift_case"] == 3
    assert (await o.conv()).linked_conversation_id == recipient.id
    assert "Do NOT send the bill" in o.followups[0][1]  # case 3: no payment yet


async def test_gift_recipient_turn_gets_the_gift_context(o):
    conv, alert_id = await waiting(o, R.GIFT_ORDER, "طلب هدية")
    await o.h.store.set_fields(conv.id, booking_draft=GIFT)
    o.h.model.add([text("تمام")])
    out = await o.owner.approve(alert_id, None, "owner")
    await o.owner.drain()
    rid = uuid.UUID(out["gift"]["recipient_conversation_id"])
    await o.h.store.add_message(rid, "in", "text", text="هلا، شكراً! متى يوصل؟",
                                created_at=o.h.clock.now)  # fmt: skip
    await o.h.store.touch(rid, customer_at=o.h.clock.now)
    o.h.model.add([text("هلا فيكم 💜 أي يوم يناسبكم؟")])
    await o.h.orch.handle_turn(rid)
    ctx = o.h.model.requests[-1]["messages"][-1]["content"]
    assert "GIFT RECIPIENT" in ctx and "سارة" in ctx and "date and slot" in ctx
    assert "never discuss prices" in ctx


async def test_gift_with_missing_details_is_refused(o):
    conv, alert_id = await waiting(o, R.GIFT_ORDER, "طلب هدية")
    await o.h.store.set_fields(conv.id, booking_draft={**GIFT, "recipient_phone": None})
    with pytest.raises(OwnerError, match="recipient_phone"):
        await o.owner.approve(alert_id, None, "owner")
    assert not [s for s in o.h.sent() if s.kind == "template"]


# ---- takeover / handback / manual messages ---------------------------------------------
async def test_takeover_silences_the_bot_and_handback_resumes(o):
    conv, _ = await waiting(o)
    assert (await o.owner.takeover(conv.id)) == {"mode": "human"}
    assert await o.h.customer("في أحد؟") is None and o.h.model.requests == []
    # an open blocking alert: back to waiting_owner, not bot
    assert (await o.owner.handback(conv.id, None)) == {"mode": "waiting_owner"}


async def test_handback_with_a_note_lets_the_bot_continue(o):
    conv = await o.conv()
    await o.owner.takeover(conv.id)
    await o.h.store.add_message(conv.id, "in", "text", text="تمام", created_at=o.h.clock.now)
    o.h.model.add([text("أبشروا 💜 نكمل معاكم")])
    assert (await o.owner.handback(conv.id, "كلمتها، كملي الحجز")) == {"mode": "bot"}
    await o.owner.drain()
    assert "كلمتها، كملي الحجز" in o.followups[0][1]


async def test_manual_message(o):
    conv, _ = await waiting(o)
    out = await o.owner.send_message(conv.id, "هلا، معاكم وفاء من ليلي سيرفس")
    m = await o.h.store.get_message(uuid.UUID(out["message_id"]))
    assert m.author == "owner" and not m.is_draft
    o.h.clock.now += timedelta(hours=25)
    with pytest.raises(OwnerError) as e:
        await o.owner.send_message(conv.id, "هلا")
    assert e.value.status == 409


# ---- payment link / deema ------------------------------------------------------------------
async def submitted(o):
    conv = await o.conv()
    state = await o.h.state()
    ex = ToolExecutor(o.h.deps)
    await ex.execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    await ex.execute(state, "build_quote", {})
    out, _ = await ex.execute(state, "submit_for_payment", {"payment_method": "link"})
    assert out["status"] == "submitted"
    await o.recent_customer_message()
    return conv


async def test_payment_link_needs_a_payment_hold(o):
    conv = await o.conv()
    await o.recent_customer_message()
    with pytest.raises(OwnerError) as e:
        await o.owner.send_payment_link(conv.id, "https://pay.example/1")
    assert e.value.status == 409


async def test_payment_link_is_sent_and_closes_the_alert(o):
    conv = await submitted(o)
    out = await o.owner.send_payment_link(conv.id, "https://pay.example/knet/1")
    assert out["hold_until"] == "12:00"  # 10:00 + 120 min, Kuwait time
    sent = o.h.sent()[-1].payload["text"]
    assert "https://pay.example/knet/1" in sent and "12:00" in sent
    [alert] = await o.h.store.alerts_for(conv.id)
    assert alert.status == "resolved" and alert.owner_note == "payment link sent"
    with pytest.raises(OwnerError):
        await o.owner.send_payment_link(conv.id, "http://insecure")


async def test_confirm_deema(o):
    conv = await submitted(o)
    await o.h.store.create_alert(conv.id, R.PAYMENT_PROOF_RECEIVED, "صورة إشعار")
    out = await o.owner.confirm_deema(conv.id, None, "owner")
    assert out == {"alerts_closed": 1, "customer_told": True}
    assert "deema_confirmed_at" in (await o.conv()).booking_draft
    assert "وصلنا الإشعار" in o.h.sent()[-1].payload["text"]


# ---- drafts and feedback ---------------------------------------------------------------------
async def test_drafts_approve_edit_discard(tmp_path):
    from tests.owner.conftest import make_owner_side

    o = make_owner_side(tmp_path, bot_mode="draft")
    o.h.model.add([tool("send_media", {"media_id": "general_prices"})], [text("هلا 💜")])
    await o.h.customer("السلام عليكم")
    conv = await o.conv()
    drafts = await o.owner.drafts()
    assert [d["kind"] for d in drafts] == ["text", "image"] and o.h.sent() == []

    await o.owner.approve_draft(drafts[0]["id"], text="هلا والله 💜")
    assert o.h.sent()[0].payload["text"] == "هلا والله 💜"
    assert (await o.h.store.get_message(drafts[0]["id"])).text == "هلا والله 💜"
    await o.owner.discard_draft(drafts[1]["id"])
    assert await o.owner.drafts() == [] and len(o.h.sent()) == 1

    with pytest.raises(OwnerError):
        await o.owner.discard_draft(drafts[1]["id"])
    await o.owner.feedback(drafts[0]["id"], 1, "حلو", "owner")
    assert o.h.store.feedback == [{"message_id": drafts[0]["id"], "rating": 1, "note": "حلو",
                                   "created_by": "owner"}]  # fmt: skip
    _ = conv


async def test_approve_all_drafts_in_order(tmp_path):
    from tests.owner.conftest import make_owner_side

    o = make_owner_side(tmp_path, bot_mode="draft")
    o.h.model.add([tool("send_media", {"media_id": "general_prices"})], [text("هلا 💜")])
    await o.h.customer("السلام عليكم")
    out = await o.owner.approve_all_drafts((await o.conv()).id)
    assert out == {"sent": 2} and [s.kind for s in o.h.sent()] == ["text", "image"]


async def test_conversation_view_and_lists(o):
    conv, alert_id = await waiting(o)
    view = await o.owner.conversation(conv.id)
    assert view["conversation"]["mode"] == "waiting_owner"
    assert [m["text"] for m in view["messages"]] == ["أبي ضيافة موج باكر"]
    assert view["alerts"][0]["id"] == alert_id
    [row] = await o.owner.conversations()
    assert row["open_alerts"] == 1 and row["drafts"] == 0
    [a] = await o.owner.alerts()
    assert a["phone"] == conv.phone and a["reason"] == "under_24h"


async def test_same_request_approved_is_not_escalated_again(o):
    conv = await o.conv()
    state = await o.h.state()
    ex = ToolExecutor(o.h.deps)
    await ex.execute(state, "save_booking_details", {"fields": {
        "package": "diyafa_mawj", "date": "2026-12-05", "slot": "morning"}})  # fmt: skip
    out, _ = await ex.execute(
        state, "escalate_to_owner", {"reason": "under_24h", "summary": "باكر"}
    )
    o.h.model.add([text("أبشروا 💜")])
    await o.owner.approve(uuid.UUID(out["alert_id"]), "نقدر، كملي", "owner")
    await o.owner.drain()
    assert "do NOT call hold_slot" in o.followups[0][1]

    state = await o.h.state()  # a later turn: the same request comes up again
    out, _ = await ex.execute(state, "check_availability",
                              {"package": "diyafa_mawj", "date": "2026-12-05", "slot": "morning"})  # fmt: skip
    assert out["escalate"] == "under_24h"
    out, _ = await ex.execute(
        state, "escalate_to_owner", {"reason": "under_24h", "summary": "باكر"}
    )
    assert out == {"status": "already_approved", "owner_note": "نقدر، كملي",
                   "note": "the owner already approved this; follow the owner's note"}  # fmt: skip
    assert len(o.h.store.alerts) == 1 and (await o.conv()).mode == "bot"
    # a different date is a new request
    await ex.execute(
        state, "save_booking_details", {"fields": {"date": "2026-12-05", "slot": "evening"}}
    )
    out, _ = await ex.execute(
        state, "escalate_to_owner", {"reason": "under_24h", "summary": "العصر"}
    )
    assert out["status"] == "escalated" and len(o.h.store.alerts) == 2
    _ = conv
