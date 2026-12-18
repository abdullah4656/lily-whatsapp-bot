import pytest

from app.ai.guard import GuardContext, check_reply
from app.ai.tools import DEFERRAL, money_values

QUOTE = "ستاند دفوة 38 دك\nتوصيل السالمية 3 دك\n\nالإجمالي: 41 دك"


def ctx(**kw) -> GuardContext:
    base = dict(
        conversation_outputs=[], turn_outputs=[], availability=[], quote_text=None,
        held_this_turn=False, has_active_hold=False, stage="collecting", waiting_at_start=False,
    )  # fmt: skip
    base.update(kw)
    return GuardContext(**base)


def problems(text: str, **kw) -> list[str]:
    return [p.split(":")[0] for p in check_reply(text, ctx(**kw)).problems]


# ---- money ---------------------------------------------------------------------------
def test_amount_without_tool_is_rejected():
    assert problems("سعر ستاند دفوة 38 دك") == ["money"]


def test_amount_from_this_turn_or_earlier_is_fine():
    assert problems("سعره 38 دك", turn_outputs=[{"price": "38"}]) == []
    assert problems("سعره 38 دك", conversation_outputs=[{"price": "38"}]) == []
    assert problems("The fee is KWD 3", turn_outputs=[{"status": "found", "fee": "3"}]) == []


@pytest.mark.parametrize(
    "reply",
    ["٣٨ د.ك", "38 KD", "38KWD", "38 دينار", "د.ك 38", "38.5 دك"],
)
def test_amount_formats(reply):
    assert problems(reply) == ["money"]


def test_numbers_outside_money_keys_do_not_count():
    # a date or a count in a tool output is not a price
    assert problems("10 دك", turn_outputs=[{"date": "2026-12-10", "cups": 10}]) == ["money"]


def test_quote_text_amounts_count():
    assert problems(QUOTE, turn_outputs=[{"status": "ok", "text": QUOTE, "total": "41"}],
                    quote_text=QUOTE) == []  # fmt: skip


def test_money_values_collects_only_money_keys():
    vals = money_values([{"price": "38", "addons": [{"price": "2"}], "date": "2026-12-10"}])
    assert {format(v, "f") for v in vals} == {"38", "2"}


# ---- availability --------------------------------------------------------------------
def test_available_claim_needs_a_check_this_turn():
    assert problems("الموعد متوفر ✨") == ["availability"]
    assert problems("The slot is available") == ["availability"]
    assert problems("الموعد متوفر ✨", availability=[{"status": "available"}]) == []


def test_not_available_and_definite_forms_are_not_claims():
    assert problems("للأسف مو متوفر ذاك اليوم") == []
    assert problems("هذي المحلات المتوفرة عندنا") == []
    assert problems("It is not available that day") == []
    assert problems("The slot is unavailable") == []


def test_available_claim_with_other_status_is_rejected():
    assert problems("متوفر", availability=[{"status": "package_booked"}]) == ["availability"]


# ---- forbidden -----------------------------------------------------------------------
@pytest.mark.parametrize(
    "reply",
    ["تفضلوا [SEND_MEDIA: prices]", "(مرفق صورة الأسعار)", "I am a bot", "As an AI",
     "أنا البوت", "ذكاء اصطناعي", "python"],
)  # fmt: skip
def test_forbidden(reply):
    assert "forbidden" in problems(reply)


def test_words_containing_ai_are_fine():
    assert problems("We said hi, and it was raining in Dubai") == []


# ---- confirmation ----------------------------------------------------------------------
def test_confirmed_only_after_payment():
    assert problems("تم تأكيد الحجز ✨") == ["confirmation"]
    assert problems("Your booking is confirmed") == ["confirmation"]
    assert problems("تم تأكيد الحجز ✨", stage="confirmed") == []


def test_booked_needs_a_hold():
    assert problems("تم الحجز لكم") == ["confirmation"]
    assert problems("حجزنا لكم الموعد مؤقتاً", held_this_turn=True) == []
    assert problems("حجزنا لكم الموعد مؤقتاً", has_active_hold=True) == []
    # the approved soft-hold phrase talks about confirming later: fine
    assert (
        problems("ردوا علينا خلال ساعة عشان نثبت لكم الموعد قبل لا ينحجز", held_this_turn=True)
        == []
    )


# ---- deferral, length, empty --------------------------------------------------------------
def test_deferral_not_repeated_while_waiting():
    assert problems(DEFERRAL["general"], waiting_at_start=True) == ["deferral"]
    assert problems(DEFERRAL["general"]) == []


def test_length_excludes_the_bill():
    long_bill = "\n".join(f"إضافة {i} 2 دك" for i in range(80))
    out = [{"text": long_bill}]
    assert problems(long_bill + "\nحابين رابط الدفع؟", turn_outputs=out, quote_text=long_bill) == []
    assert problems("ا" * 701) == ["length"]


def test_empty():
    assert problems("  ") == ["empty"]


def test_alternatives_from_the_same_check_may_be_offered():
    booked = {"status": "package_booked", "alternatives": [{"package": "lily_cake", "slot": "evening"}],
              "other_slot_free_for_this_package": False}  # fmt: skip
    assert (
        problems("ستاند نسيم محجوز، بس ضيافة ليلي كيك متوفرة نفس الوقت", availability=[booked])
        == []
    )
    other_slot = {"status": "package_booked", "alternatives": [],
                  "other_slot_free_for_this_package": True}  # fmt: skip
    assert problems("متوفر لكم نفس اليوم الصبح", availability=[other_slot]) == []
    nothing = {
        "status": "period_full",
        "alternatives": [],
        "other_slot_free_for_this_package": False,
    }
    assert problems("متوفر", availability=[nothing]) == ["availability"]


@pytest.mark.parametrize(
    "reply",
    ["يوم 25 ديسمبر ما هو متوفر عندنا", "الموعد ماهو متوفر", "الستاند مو متوفر يوم الجمعة",
     "الباكج غير متوفر حالياً", "ضيافة الورد مب متوفرة", "It is not available that day"],
)  # fmt: skip
def test_negated_availability_is_not_a_claim(reply):
    assert check_reply(reply, ctx()).ok, check_reply(reply, ctx()).problems


@pytest.mark.parametrize(
    "reply",
    ["يصير التغيير إذا كان الموعد الجديد متوفر", "نقدر نغيره لو الموعد متوفر", "We can move it if the new date is available"],
)  # fmt: skip
def test_conditional_availability_is_not_a_claim(reply):
    assert check_reply(reply, ctx()).ok


@pytest.mark.parametrize("reply", ["إذا تبون، الموعد متوفر يوم 20", "الموعد متوفر، إذا تبون نحجزه"])
def test_claim_next_to_a_condition_is_still_a_claim(reply):
    assert not check_reply(reply, ctx()).ok


# ---- booking details only after a yes (client 2026-12-16) ----------------------------------
@pytest.mark.parametrize(
    "reply",
    ["لاعتماد الطلب يرجى تعبئة البيانات التالية:", "عطونا المنطقة والقطعة والشارع",
     "شنو عنوانكم؟"],
)  # fmt: skip
def test_booking_details_before_a_yes_are_rejected(reply):
    assert problems(reply, form_sent=False) == ["too early"]


def test_booking_details_after_the_form_or_given_by_the_customer_are_fine():
    assert problems("باقي رقم المنزل", form_sent=True) == []
    assert problems("باقي رقم المنزل", form_sent=False, has_address=True) == []
    assert problems("التوصيل للجابرية 3 دك", form_sent=False, turn_outputs=[{"fee": "3"}]) == []


# ---- talking about the customer instead of to them (seen in a test run 2026-12-17) ----------
@pytest.mark.parametrize(
    "reply",
    ["الصورة ضيافة الورد، فسألتهم عن الفترة وبس.\n\nفترة صباحية أو مسائية؟",
     "العميلة تبي ضيافة الورد", "The customer wants Rose."],
)  # fmt: skip
def test_meta_commentary_is_rejected(reply):
    assert "meta" in problems(reply)


@pytest.mark.parametrize(
    "reply",
    ["لأن زيادة عدد الأكواب ترفع سعر الباكج، فخلينا الزيادة حسب رغبة الزبون 💜",
     "ضيافة الورد 47 دك 💜", "تقدرون ترسلون الصورة اللي تبونها للإطار"],
)  # fmt: skip
def test_normal_replies_are_not_meta(reply):
    assert "meta" not in problems(reply, turn_outputs=[{"price": "47"}])
