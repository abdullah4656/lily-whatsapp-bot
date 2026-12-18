from datetime import date

import pytest

from app.ai.tools import DEFERRAL, TOOL_NAMES, TOOLS
from app.domain.enums import FloorRule, Slot
from app.repositories.fake_booking import FakeBooking

from .conftest import DAFWA_FIELDS, PHONE


async def run(h, executor, name, inp=None, state=None):
    state = state or await h.state()
    out, is_error = await executor.execute(state, name, inp or {})
    return out, is_error, state


def test_tool_definitions_are_well_formed():
    assert len(TOOLS) == 14 and len(set(TOOL_NAMES)) == 14
    for t in TOOLS:
        schema = t["input_schema"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])
        assert t["description"]


async def test_current_datetime(h, executor):
    out, err, _ = await run(h, executor, "get_current_datetime")
    assert not err and out["date"] == "2026-12-04" and out["weekday_en"] == "Friday"
    assert out["next_days"][0] == {"date": "2026-12-05", "weekday_en": "Saturday",
                                   "weekday_ar": "السبت"}  # fmt: skip
    assert len(out["next_days"]) == 14


async def test_package_info_has_live_prices(h, executor):
    out, err, _ = await run(h, executor, "get_package_info", {"package": "stand_naseem"})
    assert not err and out["price"] == "38" and out["detail_media_id"] == "stand_naseem_details"
    cups = {a["key"]: a["price"] for a in out["addons"]}
    assert cups["cups_10"] == "2" and "cups_30" not in cups  # Naseem: +10 / +20 only


async def test_package_list_hides_tawziat(h, executor):
    out, _, _ = await run(h, executor, "get_package_info")
    keys = [p["package"] for p in out["packages"]]
    assert "stand_tawziat" not in keys and len(keys) == 6


async def test_unknown_package_is_an_error(h, executor):
    out, err, _ = await run(h, executor, "get_package_info", {"package": "nope"})
    assert err and "unknown package" in out["error"]


async def test_bad_input_never_raises(h, executor):
    out, err, _ = await run(h, executor, "check_availability", {"package": "lily_cake"})
    assert err and out["error"] == "date is required"
    out, err, _ = await run(h, executor, "check_availability",
                            {"package": "lily_cake", "date": "20/12", "slot": "evening"})  # fmt: skip
    assert err and "YYYY-MM-DD" in out["error"]
    out, err, _ = await run(h, executor, "no_such_tool")
    assert err


async def test_availability_and_escalations(h, executor):
    out, _, state = await run(h, executor, "check_availability",
                              {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "available" and state.availability == [out]

    out, _, state = await run(h, executor, "check_availability",
                              {"package": "lily_cake", "date": "2026-12-05", "slot": "morning"})  # fmt: skip
    assert out["status"] == "under_24h" and out["escalate"] == "under_24h"
    assert state.pending_escalations == {"under_24h": "check_availability"}

    out, _, _ = await run(h, executor, "check_availability",
                          {"package": "stand_tawziat", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "needs_owner" and out["escalate"] == "tawziat_request"


async def test_period_full_does_not_escalate_by_itself(h, executor):
    day = date(2026, 12, 20)
    h.booking.bookings += [FakeBooking("product-8811192189125", day, Slot.EVENING),
                           FakeBooking("new-product", day, Slot.EVENING)]  # fmt: skip
    out, _, state = await run(h, executor, "check_availability",
                              {"package": "diyafa_rose", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "period_full"
    assert out["escalate_if_customer_insists"] == "period_full" and not state.pending_escalations


async def test_requested_time(h, executor):
    out, _, state = await run(h, executor, "check_requested_time",
                              {"slot": "morning", "requested_time": "7 ونص الصبح"})  # fmt: skip
    assert out["status"] == "inside_window" and out["preferred_time"] == "07:30"
    assert "approved_phrase" in out

    out, _, state = await run(h, executor, "check_requested_time",
                              {"slot": "morning", "requested_time": "11 الصبح"})  # fmt: skip
    assert out["status"] == "outside_window" and "escalate" not in out
    assert out["escalate_after_collecting"] == "outside_window_time"
    assert not state.pending_escalations  # collect first, then the model escalates

    out, _, _ = await run(h, executor, "check_requested_time",
                          {"slot": "evening", "requested_time": ""})  # fmt: skip
    assert out["status"] == "window_only" and out["window"]["delivery_from"] == "14:30"


async def test_logistics_and_delivery_fee(h, executor):
    out, _, _ = await run(h, executor, "check_logistics", {"package": "ice_cream", "floor": "2"})
    assert out == {"status": "ground_only"}
    assert h.catalog.package("ice_cream").floor_rule is FloorRule.GROUND_ONLY
    out, _, _ = await run(h, executor, "get_delivery_fee", {"area": "سالمية"})
    assert out["status"] == "found" and out["fee"] == "3"
    out, _, state = await run(h, executor, "get_delivery_fee", {"area": "مزرعة بالعبدلي"})
    assert out["escalate"] == "unknown_area" and "unknown_area" in state.pending_escalations


async def test_save_details_persists_the_draft(h, executor):
    out, err, state = await run(h, executor, "save_booking_details",
                                {"fields": {"package": "stand_dafwa", "date": "2026-12-20"}})  # fmt: skip
    assert not err and out["saved"] == ["package", "date"]
    conv = await h.conversation()
    assert conv.booking_draft["package"] == "stand_dafwa"
    assert conv.booking_draft["phone"] == PHONE  # the WhatsApp number by default
    assert conv.stage == "collecting" and state.stage == "collecting"


async def test_save_details_needs_fields(h, executor):
    out, err, _ = await run(h, executor, "save_booking_details", {"fields": {}})
    assert err


async def test_build_quote(h, executor):
    out, _, state = await run(h, executor, "build_quote")
    assert out == {"status": "incomplete", "missing": ["package"]}
    await run(h, executor, "save_booking_details", {"fields": DAFWA_FIELDS}, state)
    out, _, state = await run(h, executor, "build_quote", state=state)
    assert out["status"] == "ok" and out["total"] == "41"
    assert out["text"].endswith("الإجمالي: 41 دك\nمع ديمه الحساب: 10.25 دك")
    assert state.quote_text == out["text"]
    conv = await h.conversation()
    assert conv.stage == "quoted" and conv.booking_draft["quote"]["total"] == "41"


async def test_send_media(h, executor):
    out, _, state = await run(h, executor, "send_media", {"media_id": "general_prices"})
    assert out == {"status": "queued"}
    await run(h, executor, "send_media", {"media_id": "general_prices"}, state)
    assert state.queued_media == ["general_prices"]  # no duplicates
    (h.media.media_dir / "vendors_overview.jpg").unlink()  # a file missing on the server
    out, _, _ = await run(h, executor, "send_media", {"media_id": "vendors_overview"})
    assert out["status"] == "unavailable"
    out, err, _ = await run(h, executor, "send_media", {"media_id": "nope.jpg"})
    assert err


async def test_hold_slot(h, executor):
    out, _, state = await run(h, executor, "hold_slot")
    assert out == {"status": "incomplete", "missing": ["package", "date", "slot"]}
    await run(h, executor, "save_booking_details",
              {"fields": {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"}}, state)  # fmt: skip
    out, _, state = await run(h, executor, "hold_slot", state=state)
    assert out["status"] == "held" and out["minutes"] == 60 and state.held
    conv = await h.conversation()
    assert str(conv.active_hold_id) == out["hold_id"]
    assert len(h.booking.holds) == 1


async def test_submit_for_payment(h, executor):
    state = await h.state()
    await run(h, executor, "save_booking_details", {"fields": DAFWA_FIELDS}, state)
    await run(h, executor, "build_quote", state=state)
    out, _, state = await run(h, executor, "submit_for_payment", {"payment_method": "link"}, state)
    assert out["status"] == "submitted" and out["hold_minutes"] == 120
    conv = await h.conversation()
    assert conv.stage == "awaiting_payment" and conv.mode == "bot"  # non-blocking alert
    [alert] = h.store.alerts
    assert alert["reason"] == "booking_ready_for_payment" and not alert["blocking"]
    assert alert["summary"].startswith("🔔 حجز جاهز – ستاند دفوة – الأحد 20/12 مساءً – سلوى")
    assert alert["payload"]["total"] == "41"
    [hold] = h.booking.holds.values()
    assert hold.hold_type.value == "payment"


async def test_submit_shows_a_changed_bill_first(h, executor):
    state = await h.state()
    await run(h, executor, "save_booking_details", {"fields": DAFWA_FIELDS}, state)
    state.draft["quote"] = {"total": "40", "text": "old"}
    out, _, _ = await run(h, executor, "submit_for_payment", {"payment_method": "deema"}, state)
    assert out["status"] == "bill_changed" and out["total"] == "41"
    assert not h.booking.holds


async def test_submit_too_close_escalates_under_24h(h, executor):
    # 25.5 h before the slot: a 2 h payment hold would end inside the 24 h window (§14.12 (a))
    h.clock.now = h.clock.now.replace(hour=13)
    state = await h.state()
    fields = {**DAFWA_FIELDS, "date": "2026-12-05", "slot": "evening"}
    await run(h, executor, "save_booking_details", {"fields": fields}, state)
    await run(h, executor, "build_quote", state=state)
    out, _, state = await run(h, executor, "submit_for_payment", {"payment_method": "link"}, state)
    assert out["escalate"] == "under_24h" and not h.booking.holds


async def test_escalate_blocking_and_duplicates(h, executor):
    out, _, state = await run(h, executor, "escalate_to_owner",
                              {"reason": "gift_order", "summary": "طلب هدية"})  # fmt: skip
    assert out["status"] == "escalated" and out["blocking"]
    assert out["say_once"] == DEFERRAL["general"]
    assert state.mode == "waiting_owner" and (await h.conversation()).mode == "waiting_owner"
    out, _, _ = await run(h, executor, "escalate_to_owner",
                          {"reason": "gift_order", "summary": "again"})  # fmt: skip
    assert out["status"] == "already_with_owner" and len(h.store.alerts) == 1


async def test_escalate_phrases(h, executor):
    out, _, _ = await run(h, executor, "escalate_to_owner",
                          {"reason": "outside_window_time", "summary": "11 الصبح"})  # fmt: skip
    assert out["say_once"] == DEFERRAL["stand"]
    state = await h.state()
    state.language = "en"
    out, _, _ = await run(h, executor, "escalate_to_owner",
                          {"reason": "complaint", "summary": "late"}, state)  # fmt: skip
    assert out["say_once"] == DEFERRAL["en"]


async def test_system_only_reasons_are_refused(h, executor):
    out, err, _ = await run(h, executor, "escalate_to_owner",
                            {"reason": "payment_proof_received", "summary": "x"})  # fmt: skip
    assert err and not h.store.alerts


async def test_waiting_for_owner_disables_booking_tools(h, executor):
    state = await h.state()
    state.mode = "waiting_owner"
    for name in ("check_availability", "hold_slot", "build_quote", "submit_for_payment"):
        out, err, _ = await run(h, executor, name, {}, state)
        assert err and out["error"] == "not_available_while_waiting_for_owner"
    out, err, _ = await run(h, executor, "get_package_info", {"package": "lily_cake"}, state)
    assert not err


async def test_customer_changed_date_withdraws_the_owner_question(h, executor):
    out, _, state = await run(h, executor, "escalate_to_owner",
                              {"reason": "under_24h", "summary": "باكر الصبح"})  # fmt: skip
    assert state.mode == "waiting_owner"
    out, err, state = await run(h, executor, "withdraw_owner_request",
                                {"what_changed": "صار الخميس الياي"}, state)  # fmt: skip
    assert not err and out["status"] == "withdrawn" and out["closed"] == ["under_24h"]
    assert state.mode == "bot" and (await h.conversation()).mode == "bot"
    [alert] = h.store.alerts
    assert alert["status"] == "resolved" and alert["resolved_by"] == "bot"
    assert "الخميس" in alert["owner_note"]
    out, err, _ = await run(h, executor, "get_current_datetime", {}, state)
    assert not err


async def test_other_owner_questions_cannot_be_withdrawn(h, executor):
    _, _, state = await run(h, executor, "escalate_to_owner",
                            {"reason": "complaint", "summary": "تأخير"})  # fmt: skip
    out, err, state = await run(h, executor, "withdraw_owner_request",
                                {"what_changed": "x"}, state)  # fmt: skip
    assert not err and out["status"] == "nothing_to_withdraw"
    assert state.mode == "waiting_owner" and h.store.alerts[0]["status"] == "open"


async def test_withdraw_keeps_waiting_while_another_question_is_open(h, executor):
    _, _, state = await run(h, executor, "escalate_to_owner",
                            {"reason": "under_24h", "summary": "باكر"})  # fmt: skip
    _, _, state = await run(h, executor, "escalate_to_owner",
                            {"reason": "hostess_request", "summary": "عاملة"}, state)  # fmt: skip
    out, _, state = await run(h, executor, "withdraw_owner_request",
                              {"what_changed": "الأسبوع الياي"}, state)  # fmt: skip
    assert out["still_waiting_on"] == ["hostess_request"] and state.mode == "waiting_owner"


async def test_every_call_is_logged(h, executor):
    await run(h, executor, "get_current_datetime")
    await run(h, executor, "get_delivery_fee", {"area": "السالمية"})
    assert [e.tool for e in h.tool_logs.entries] == ["get_current_datetime", "get_delivery_fee"]
    assert h.tool_logs.entries[1].output["fee"] == "3"


# ---- fixed client messages, built by code (2026-12-16) ----------------------------------
async def test_availability_says_the_clients_exact_text(h, executor):
    out, _, _ = await run(h, executor, "check_availability",
                          {"package": "stand_dafwa", "date": "2026-12-16", "slot": "evening"})  # fmt: skip
    assert out["say"] == "ستاند دفوة يوم الأربعاء 16/12\nالفترة المسائية متوفر ✅\nحابين تحجزون؟"
    h.booking.bookings.append(
        FakeBooking("product-8811194319045", date(2026, 12, 20), Slot.MORNING)
    )
    out, _, _ = await run(h, executor, "check_availability",
                          {"package": "stand_dafwa", "date": "2026-12-20", "slot": "morning"})  # fmt: skip
    assert out["status"] == "package_booked"
    assert out["say"] == "نعتذر منكم، هالباكج بهالفترة محجوز والله 💜"


async def test_booking_form_needs_package_date_and_slot(h, executor):
    out, _, state = await run(h, executor, "start_booking_form")
    assert out["status"] == "incomplete" and not state.form_sent


@pytest.mark.parametrize(
    ("package", "lines"),
    [("stand_naseem", []), ("ice_cream", []),
     ("stand_dafwa", ["العبارات المطلوبة (5 كحد أقصى):"]),
     ("diyafa_mawj", ["محلات الصواني (شوكولاتة، حلو عربي، موالح):", "العبارة (4 كلمات كحد أقصى):"])],
)  # fmt: skip
async def test_booking_form_is_the_clients_form(h, executor, package, lines):
    state = await h.state()
    await run(h, executor, "save_booking_details",
              {"fields": {"package": package, "date": "2026-12-16", "slot": "evening"}}, state)  # fmt: skip
    out, _, state = await run(h, executor, "start_booking_form", {}, state)
    assert out["say"].split("\n") == [
        "لاعتماد الطلب يرجى تعبئة البيانات التالية:", "",
        "اليوم/التاريخ: الأربعاء 16/12", "الوقت: مسائي", "الساعة:",
        "العنوان (المنطقة، القطعة، الشارع، المنزل، الدور):", *lines,
    ]  # fmt: skip
    assert state.form_sent and (await h.conversation()).booking_draft["form_sent"] is True
