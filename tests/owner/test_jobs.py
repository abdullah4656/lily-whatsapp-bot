from dataclasses import replace
from datetime import date, timedelta

from app.ai.tools import ToolExecutor
from app.domain.enums import EscalationReason, HoldStatus, HoldType, Slot
from app.owner.notify import template_param
from app.owner.texts import STILL_CHECKING
from tests.ai.conftest import DAFWA_FIELDS
from tests.owner.conftest import OWNER, make_owner_side

R = EscalationReason


async def escalated(o, reason=R.UNDER_24H, in_window=True):
    conv = await o.conv()
    if in_window:
        await o.recent_customer_message()
    alert_id = await o.h.store.create_alert(conv.id, reason, "ضيافة موج\nباكر")
    if reason.is_blocking:
        await o.h.store.set_fields(conv.id, mode="waiting_owner")
    return conv, alert_id


def owner_messages(o):
    return [s for s in o.h.sent() if s.to == OWNER]


def customer_messages(o):
    return [s for s in o.h.sent() if s.to != OWNER]


# ---- owner alerts + 15-minute rule ------------------------------------------------------
async def test_new_alert_is_sent_to_the_owner_once(o):
    conv, alert_id = await escalated(o)
    o.age_alerts(1)
    assert (await o.alert_jobs.run_once())["notified"] == 1
    [m] = owner_messages(o)
    assert m.kind == "template" and m.payload["name"] == "owner_alert"
    summary = m.payload["params"][0]
    assert summary.startswith("🔔 حجز خلال أقل من 24 ساعة – Salwa (+96550000000)")
    assert "\n" not in summary  # Meta refuses new lines in template parameters
    assert (await o.h.store.get_alert(alert_id)).owner_notified_at == o.h.clock.now
    await o.alert_jobs.run_once()
    assert len(owner_messages(o)) == 1


async def test_after_15_minutes_owner_reminder_and_one_still_checking(o):
    conv, alert_id = await escalated(o)
    await o.h.store.create_alert(conv.id, R.HOSTESS_REQUEST, "عاملة")  # 2 blocking alerts
    o.age_alerts(16)
    counts = await o.alert_jobs.run_once()
    assert counts == {"notified": 2, "reminded": 2, "customers": 1}
    assert [m.payload["params"][0][:9] for m in owner_messages(o)].count("⏰ تذكير (") == 2
    [c] = customer_messages(o)
    assert c.payload["text"] == STILL_CHECKING["ar"]
    assert (await o.alert_jobs.run_once()) == {"notified": 0, "reminded": 0, "customers": 0}


async def test_still_checking_only_inside_the_window(o):
    conv, alert_id = await escalated(o, in_window=False)
    o.age_alerts(16)
    counts = await o.alert_jobs.run_once()
    assert counts["customers"] == 0 and customer_messages(o) == []
    assert (await o.h.store.get_alert(alert_id)).customer_notified_at is not None  # never later


async def test_non_blocking_alert_reminds_the_owner_only(o):
    await escalated(o, R.BOOKING_READY_FOR_PAYMENT)
    o.age_alerts(20)
    assert (await o.alert_jobs.run_once())["customers"] == 0
    assert len(owner_messages(o)) == 2 and customer_messages(o) == []


async def test_no_customer_message_in_human_mode(o):
    conv, _ = await escalated(o)
    await o.h.store.set_fields(conv.id, mode="human")
    o.age_alerts(20)
    await o.alert_jobs.run_once()
    assert customer_messages(o) == []


async def test_without_an_owner_number_alerts_stay_in_the_inbox(tmp_path):
    o = make_owner_side(tmp_path, owner_phone=None)
    conv, alert_id = await escalated(o)
    await o.alert_jobs.run_once()
    assert o.h.sent() == [] and (await o.h.store.get_alert(alert_id)).owner_notified_at


async def test_draft_mode_still_checking_is_a_draft(tmp_path):
    o = make_owner_side(tmp_path, bot_mode="draft")
    await escalated(o)
    o.age_alerts(16)
    await o.alert_jobs.run_once()
    assert customer_messages(o) == []
    [d] = await o.h.store.list_drafts()
    assert d.text == STILL_CHECKING["ar"] and d.author == "system"


def test_template_param_cleaning():
    assert template_param("a\n\nb\t  c     d") == "a b c d"
    assert len(template_param("x" * 2000)) == 900


# ---- holds: reminder, expiry, conversion -------------------------------------------------
async def payment_hold(o):
    state = await o.h.state()
    ex = ToolExecutor(o.h.deps)
    await ex.execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    await ex.execute(state, "build_quote", {})
    out, _ = await ex.execute(state, "submit_for_payment", {"payment_method": "link"})
    assert out["status"] == "submitted"
    await o.recent_customer_message()
    [hold] = await o.h.holds.list_active()
    return hold


async def test_payment_reminder_at_90_minutes(o):
    hold = await payment_hold(o)
    o.h.clock.now += timedelta(minutes=89)
    assert (await o.hold_jobs.run_once())["reminded"] == 0
    o.h.clock.now += timedelta(minutes=1)
    assert (await o.hold_jobs.run_once())["reminded"] == 1
    text = customer_messages(o)[-1].payload["text"]
    assert "ستاند دفوة" in text and "الأحد 20/12 مساءً" in text and "12:00" in text
    assert (await o.h.holds.get(hold.hold_id)).reminder_sent_at is not None
    assert (await o.hold_jobs.run_once())["reminded"] == 0


async def test_expired_hold_is_released_and_the_customer_told(o):
    hold = await payment_hold(o)
    o.h.clock.now += timedelta(minutes=121)
    assert (await o.hold_jobs.run_once())["expired"] == 1
    assert o.h.booking.holds[hold.hold_id].status is HoldStatus.EXPIRED
    assert (await o.h.holds.get(hold.hold_id)).status is HoldStatus.EXPIRED
    conv = await o.conv()
    assert conv.active_hold_id is None and conv.stage == "hold_expired"
    assert "انتهت مدة الحجز المؤقت" in customer_messages(o)[-1].payload["text"]
    [alert] = await o.h.store.alerts_for(conv.id)
    assert alert.reason == "booking_ready_for_payment" and alert.status == "resolved"
    # the slot is free again for everyone
    avail = await o.h.booking.slot_status("product-8811194319045", date(2026, 12, 20), Slot.EVENING)
    assert avail.value == "available"


async def test_expired_outside_the_window_uses_the_template(o):
    await payment_hold(o)
    conv = await o.conv()
    o.h.store.conversations[conv.id] = replace(
        conv, last_customer_msg_at=o.h.clock.now - timedelta(hours=30)
    )
    o.h.clock.now += timedelta(minutes=121)
    await o.hold_jobs.run_once()
    m = customer_messages(o)[-1]
    assert m.kind == "template" and m.payload["name"] == "hold_expired"
    assert m.payload["params"] == ["Salwa", "ستاند دفوة", "الأحد 20/12 مساءً"]


async def test_paid_hold_is_confirmed_by_the_backup_poll(o):
    hold = await payment_hold(o)
    o.h.booking.convert_hold(hold.hold_id)  # the order webhook created the booking
    assert await o.hold_jobs.backup_poll() == 1
    conv = await o.conv()
    assert conv.stage == "confirmed" and conv.active_hold_id is None
    assert "تم تأكيد حجز ستاند دفوة" in customer_messages(o)[-1].payload["text"]
    [alert] = await o.h.store.alerts_for(conv.id)
    assert alert.status == "resolved"
    # NOTIFY arriving after the poll (or twice) does nothing
    assert await o.conversion.handle(hold.hold_id) is False
    assert await o.hold_jobs.backup_poll() == 0


async def test_converted_hold_past_expiry_is_confirmed_not_expired(o):
    hold = await payment_hold(o)
    o.h.booking.convert_hold(hold.hold_id)
    o.h.clock.now += timedelta(minutes=130)
    assert (await o.hold_jobs.run_once())["converted"] == 1
    assert (await o.conv()).stage == "confirmed"


async def test_unknown_hold_is_ignored(o):
    import uuid

    assert await o.conversion.handle(uuid.uuid4()) is False


# ---- nudge: a second customer asks for a held slot --------------------------------------------
async def test_second_customer_nudges_the_soft_holder_once(o):
    a = await o.conv()
    state = await o.h.state()
    ex = ToolExecutor(o.h.deps)
    await ex.execute(state, "save_booking_details",
                     {"fields": {"package": "stand_naseem", "date": "2026-12-20", "slot": "evening"}})  # fmt: skip
    out, _ = await ex.execute(state, "hold_slot", {})
    assert out["status"] == "held"
    await o.recent_customer_message()

    b = await o.h.store.get_or_create("+96560000000", "Noura")
    b_state = type(state)(b, state.turn_id, {}, "new", "bot", "ar")
    for _ in range(2):  # asks twice: only one nudge
        out, _ = await ex.execute(b_state, "check_availability",
                                  {"package": "stand_dafwa", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
        assert out["status"] == "package_booked"  # the linked stand is held
    [nudge] = customer_messages(o)
    assert nudge.to == a.phone and "في طلب ثاني على نفس الموعد" in nudge.payload["text"]


async def test_payment_holds_are_not_nudged(o):
    await payment_hold(o)
    b = await o.h.store.get_or_create("+96560000000", "Noura")
    state = await o.h.state()
    b_state = type(state)(b, state.turn_id, {}, "new", "bot", "ar")
    out, _ = await ToolExecutor(o.h.deps).execute(
        b_state, "check_availability",
        {"package": "stand_dafwa", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "package_booked" and customer_messages(o) == []


async def test_own_hold_is_reported_as_held_for_you(o):
    state = await o.h.state()
    ex = ToolExecutor(o.h.deps)
    await ex.execute(state, "save_booking_details",
                     {"fields": {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"}})  # fmt: skip
    await ex.execute(state, "hold_slot", {})
    out, _ = await ex.execute(state, "check_availability",
                              {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "held_for_you" and out["hold_type"] == HoldType.SOFT.value
