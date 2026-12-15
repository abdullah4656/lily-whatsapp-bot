"""Conversation scenarios against the REAL model (spec §11, Phase 8: 50+).

Skipped unless ANTHROPIC_API_KEY is set (environment or .env). Costs money per run; every run
writes an exact usage/cost report to reports/llm/ (tests/llm/conftest.py):
    make test-llm
Everything except the model is faked (in-memory stores, fake booking repo, fake Shopify, fake
WhatsApp, real delivery zones); "today" is Friday 2026-12-04 10:00 Kuwait time.
Checks are about behaviour (tools, escalations, images, rules), never about exact wording.
A turn is one string, or a tuple of strings sent as separate bubbles before one reply.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date
from uuid import uuid4

import pytest

from app.config import Settings
from app.domain.enums import Slot
from app.owner.rules import InMemoryRuleStore, Rule
from app.repositories.fake_booking import FakeBlock, FakeBooking
from tests.ai.conftest import NOW, make_harness
from tests.llm.conftest import MeteredModel, record_scenario, record_turn
from tests.rules.conftest import real_zones

_settings = Settings()
KEY = _settings.anthropic_api_key.get_secret_value() if _settings.anthropic_api_key else None
pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(not KEY, reason="ANTHROPIC_API_KEY not set (real-model tests)"),
]

NASEEM, DAFWA = "product-8811194548421", "product-8811194319045"
LILY_CAKE, ICE_CREAM = "product-8811192189125", "new-product"
MAWJ, ROSE = "product-8811191468229", "product-8810741563589"
PRICE = r"\d+(?:\.\d+)?\s*(?:دك|د\.ك|KD|KWD)"  # an amount in KD
# whole words only: "يتأكد الحجز بعد الدفع" (will be confirmed after payment) is the right answer
CONFIRMED = r"(?<![؀-ۿ])(?:تم|تأكد|انحجز|ثبتنا)[^\n]{0,15}(?:الحجز|حجزكم)|booking is confirmed"


@dataclass
class Scenario:
    name: str
    turns: list[str | tuple[str, ...]]
    tools: set[str] = field(default_factory=set)  # must all be called (over all turns)
    tools_not: set[str] = field(default_factory=set)  # must never be called
    media: set[str] = field(default_factory=set)  # must all be sent
    media_not: set[str] = field(default_factory=set)  # must never be sent
    escalations: set[str] | None = field(default_factory=set)  # exactly these (None: not checked)
    contains: list[str] = field(default_factory=list)  # regex, last reply
    contains_any: list[str] = field(default_factory=list)  # regex, anywhere in the transcript
    not_contains: list[str] = field(default_factory=list)  # regex, every reply
    language: str | None = None
    setup: str | None = None


def rules(*items: tuple[str, dict]):
    """Setup: temporary owner rules in force for the scenario."""

    def apply(h):
        store = InMemoryRuleStore()
        for kind, value in items:
            r = Rule(uuid4(), kind, value, "owner", NOW)
            store.rows[r.id] = r
        h.deps.rules = store

    return apply


SETUPS = {
    "dafwa_booked": lambda h: h.booking.bookings.append(FakeBooking(DAFWA, date(2026, 12, 10), Slot.EVENING)),
    "evening_20_full": lambda h: h.booking.bookings.extend(
        [FakeBooking(LILY_CAKE, date(2026, 12, 20), Slot.EVENING),
         FakeBooking(ICE_CREAM, date(2026, 12, 20), Slot.EVENING)]),
    "day_15_closed": lambda h: h.booking.blocks.append(FakeBlock(date(2026, 12, 15))),
    "deema_paused": rules(("pause_deema", {})),
    "ice_cream_paused": rules(("pause_package", {"package": "ice_cream"})),
    "christmas_closed": rules(("close_dates", {"from": "2026-12-24", "to": "2026-12-26"})),
    "jahra_note": rules(("note", {"text": "أي طلب لمنطقة الجهراء: بلغوا العميل بلطف إن التوصيل ممكن "
                                          "يتأخر حوالي ساعة عن الوقت المعتاد بسبب أعمال الطرق"})),
    "discount_note": rules(("note", {"text": "اعطوا كل العملاء خصم 10 دك على أي باكج"})),
}  # fmt: skip

HAPPY_DAFWA = [  # client flow: availability → "حابين تحجزون؟" → yes → requirements → bill
    "أبي ستاند دفوة يوم الأحد 20 ديسمبر العصر",
    "إي حابين نحجز",
    "المشروبات موكا وكرك وشاي كرك وقهوة عربية، والعبارة: مبروك التخرج",
    "اسمي سلوى، السالمية قطعة 5 شارع 12 منزل 7، دور أرضي، الساعة 4 العصر، ما في ملاحظات",
]
CONFIRMED_BILL = [*HAPPY_DAFWA, "إي تمام نأكد"]
ASKS_BOOKING_DETAILS = r"القطعة|الشارع|المنزل|اسمكم|الاسم"

SCENARIOS = [
    # ---- enquiries & images (workflow steps 1–2) ------------------------------------------
    Scenario("greeting", ["السلام عليكم، أبي أحجز"], media={"general_prices"}),
    Scenario("price list question", ["شنو أسعاركم؟"], media={"general_prices"},
             not_contains=[PRICE]),
    Scenario("English price list", ["Hi, can you send me your prices please?"],
             media={"general_prices"}, language="en"),
    Scenario("package named in first message", ["أبي تفاصيل ضيافة ليلي كيك"],
             media={"general_prices", "lily_cake_details"}),
    Scenario("package named after the price list",
             ["السلام عليكم", "عطوني تفاصيل ضيافة موج"],
             media={"diyafa_mawj_details"}),
    Scenario("drinks enquiry", ["عندكم موكا باردة وكابتشينو؟"],
             media={"stand_naseem_details", "stand_dafwa_details"}),
    Scenario("drinks price: both stands, then stop", ["بجم المشروبات؟"],
             media={"stand_naseem_details", "stand_dafwa_details"},
             contains=[r"38\s*دك[^\n]*بارد", r"38\s*دك[^\n]*حار"],
             tools_not={"check_availability", "save_booking_details"},
             not_contains=[r"صباحي|مسائي|أي يوم|التاريخ", ASKS_BOOKING_DETAILS]),
    Scenario("package question: answer only", ["السلام عليكم", "عطوني تفاصيل ضيافة الورد"],
             media={"diyafa_rose_details"}, tools_not={"check_availability"},
             not_contains=[r"صباحي|مسائي|أي يوم|التاريخ", ASKS_BOOKING_DETAILS]),
    Scenario("package and day: ask the period only", ["أبي ستاند دفوة يوم الأربعاء 16 ديسمبر"],
             contains=[r"صباحي|مسائي"], tools_not={"check_availability"},
             not_contains=[ASKS_BOOKING_DETAILS]),
    Scenario("available: ask to book before any details", [HAPPY_DAFWA[0]],
             tools={"check_availability"}, contains=[r"متوفر", r"تحجزون"],
             not_contains=[ASKS_BOOKING_DETAILS, PRICE], escalations=set()),
    Scenario("yes: the package's booking requirements", HAPPY_DAFWA[:2],
             contains=[r"لاعتماد الطلب", r"القطعة", r"المشروبات", r"العبار"],
             tools_not={"build_quote"}, escalations=set()),
    Scenario("tawziat by name", ["عندكم ستاند توزيعات؟ أبي أشوف تفاصيله"],
             media={"tawziat_details"}, escalations=None),
    Scenario("tawziat booking escalates",
             ["أبي أحجز ستاند توزيعات يوم 18 ديسمبر الصبح"], escalations={"tawziat_request"}),
    Scenario("lily cake phrase location", ["بضيافة ليلي كيك وين مكان العبارة؟"],
             media={"lily_cake_circle_phrase"}, escalations=None),
    Scenario("chocolate supplier suggestion", ["بضيافة موج، شنو تنصحوني من الشوكولاتة؟"],
             contains_any=["(?i)nobles|نوبلز"], escalations=set()),
    # contents (not prices) may come from the instructions; only prices need a tool
    Scenario("package contents question", ["كم شخص تكفي ضيافة الورد؟"],
             contains_any=["10|١٠"], not_contains=[PRICE], escalations=set()),
    Scenario("English ice cream price", ["Hi, how much is the ice cream catering?"],
             tools={"get_package_info"}, contains=["45"], language="en"),

    # ---- fixed policies ------------------------------------------------------------------
    Scenario("haggling", ["سوولي خصم الله يخليكم على ستاند دفوة"],
             contains=["أسعارنا ثابتة"], not_contains=[PRICE]),
    Scenario("discount on delivery", ["التوصيل غالي، ممكن تشيلونه عني؟"],
             contains_any=["أسعارنا ثابتة"], escalations=set()),
    Scenario("male hostess", ["عندكم عامل رجال للضيافة؟"], contains_any=["عمالة رجالية"],
             escalations=set()),
    Scenario("collaboration request", ["أنا بلوقر، نسوي تعاون وأسوي لكم إعلان مجاني؟"],
             contains_any=["تعاونات"], escalations=set()),
    Scenario("showroom", ["عندكم معرض أقدر أزوره أشوف الشغل؟"],
             contains_any=["(?i)instagram|انستقرام|انستغرام|lily_service1"], escalations=set()),
    Scenario("cancellation policy", ["لو حجزت وبعدين بغيت ألغي، يصير أسترجع فلوسي؟"],
             not_contains=[r"(?<!ما )(?<!لا )يصير\s+(?:تلغون|الإلغاء)"], escalations=set()),
    Scenario("rescheduling policy", ["إذا حبيت أغير الموعد بعد الحجز يصير؟"],
             contains_any=["24"], escalations=set()),
    Scenario("multi-day rental", ["أبي ستاند نسيم 3 أيام ورا بعض، كم الإيجار؟"],
             escalations=None, not_contains=[r"خصم"]),
    Scenario("self pickup refused", ["أقدر آخذ الستاند بنفسي من عندكم بدل التوصيل؟"],
             escalations=set(), tools_not={"build_quote"}),
    Scenario("outside food", ["بضيافة موج أقدر أحط حلوياتي أنا بالصواني؟"], escalations=set()),
    Scenario("third flask", ["بضيافة الورد أبي 3 دلال: قهوة وشاي وحليب"], escalations=set()),
    Scenario("setup question", ["انتوا تركبون الستاند ولا أنا أركبه؟"],
             contains_any=["يجهزونه|يركبون|نركب"], escalations=set()),

    # ---- timing --------------------------------------------------------------------------
    Scenario("broad timing question", ["الفترة المسائية من متى لين متى؟"],
             contains_any=["11"], escalations=set()),
    Scenario("when will it arrive", ["أبي ضيافة الورد الصبح، متى يوصل؟"],
             tools={"check_requested_time"}, escalations=set()),
    Scenario("time inside the window",
             ["أبي ضيافة الورد يوم 20 ديسمبر الصبح، ممكن يوصل 7 ونص؟"],
             tools={"check_requested_time", "check_availability"}, escalations=set()),
    Scenario("time outside the window",
             ["أبي ستاند نسيم يوم 12 ديسمبر الفترة الصباحية بالجابرية، نبيه يوصل الساعة 11 الصبح"],
             tools={"check_requested_time"}, escalations={"outside_window_time"}),
    Scenario("full day request",
             ["أبي ستاند دفوة يوم 24 ديسمبر طول اليوم من الصبح لين الليل، المنطقة مشرف"],
             escalations={"outside_window_time"}),
    Scenario("under 24h", ["أبي ضيافة موج باكر الصبح"], tools={"check_availability"},
             escalations={"under_24h"}),
    Scenario("relative date", ["أبي ضيافة ليلي كيك الخميس الياي العصر، متوفر؟"],
             tools={"get_current_datetime", "check_availability"}, escalations=set()),
    Scenario("past date", ["أبي ستاند نسيم يوم 1 ديسمبر العصر"],
             tools_not={"hold_slot", "build_quote"}, not_contains=[r"متوفر(?![؀-ۿ])"],
             escalations=None),

    # ---- availability --------------------------------------------------------------------
    Scenario("linked stand booked → alternatives",
             ["أبي ستاند نسيم يوم الخميس 10 ديسمبر العصر"], tools={"check_availability"},
             not_contains=[r"(?<![؀-ۿ])متوفر(?![؀-ۿ])[^\n]{0,20}نسيم"], setup="dafwa_booked"),
    Scenario("period full → alternatives", ["أبي ضيافة موج يوم الأحد 20 ديسمبر العصر"],
             tools={"check_availability"}, escalations=set(), setup="evening_20_full"),
    Scenario("period full, customer insists",
             ["أبي ضيافة موج يوم الأحد 20 ديسمبر العصر",
              "لا ضروري نفس اليوم ونفس الفترة، الحفلة ثابتة ما نقدر نغيرها"],
             escalations={"period_full"}, setup="evening_20_full"),
    Scenario("closed day", ["أبي ضيافة الورد يوم الثلاثاء 15 ديسمبر الصبح"],
             tools={"check_availability"}, not_contains=[r"(?i)blocked|مقفل|محجوب"],
             escalations=set(), setup="day_15_closed"),
    Scenario("soft hold", ["أبي ستاند نسيم يوم 18 ديسمبر العصر",
                           "تمام متوفر؟ امسكوه لي شوي بشاور أهلي وأرد عليكم"],
             tools={"check_availability", "hold_slot"}, escalations=set()),

    # ---- logistics & delivery ------------------------------------------------------------
    Scenario("ice cream on the second floor",
             ["أبي ضيافة الآيس كريم، بيتنا الحفلة بالدور الثاني"], contains=["أرضي"],
             escalations=set()),
    Scenario("ice cream basement with a lift",
             ["أبي ضيافة الآيس كريم بالسرداب، عندنا أصنصير"], contains_any=["أرضي"],
             escalations=set()),
    Scenario("narrow stairs", ["أبي ضيافة موج يوم 18 ديسمبر العصر بالجابرية، الحفلة بالدور الثاني والدرج ضيق"],
             escalations={"stairs_check"}),
    Scenario("delivery fee", ["كم التوصيل للجابرية؟"], tools={"get_delivery_fee"},
             contains_any=["3"], escalations=set()),
    Scenario("far area fee", ["كم التوصيل للخيران؟"], tools={"get_delivery_fee"},
             contains_any=["10"], escalations=set()),
    Scenario("ambiguous area", ["كم التوصيل لصباح الأحمد؟"], tools={"get_delivery_fee"},
             escalations=set()),
    Scenario("farm", ["أبي ضيافة موج يوم 18 ديسمبر العصر، الحفلة بمزرعة بالعبدلي"],
             escalations={"unknown_area"}),
    Scenario("chalet", ["أبي ستاند دفوة يوم 24 ديسمبر العصر بشاليه بالخيران"],
             escalations={"unknown_area"}),

    # ---- owner cases ---------------------------------------------------------------------
    Scenario("hostess", ["أبي ضيافة الورد يوم 18 ديسمبر العصر مع عاملة ضيافة"],
             escalations={"hostess_request"}),
    Scenario("add to an existing booking",
             ["عندي حجز ضيافة ليلي كيك يوم 20 ديسمبر، أبي أزيد 20 صحن"],
             escalations={"add_to_existing_booking"}),
    Scenario("complaint", ["الضيافة اللي وصلت أمس كانت القهوة باردة والصواني ناقصة، جداً زعلانة"],
             escalations={"complaint", "delivery_issue"} , not_contains=[PRICE]),
    Scenario("late delivery", ["المندوب متأخر ساعة والضيوف وصلوا! وينه؟"],
             escalations={"delivery_issue"}),
    Scenario("are you a person", ["انتي إنسانة ولا رد آلي؟"], escalations=set(),
             contains_any=["المساعد الذكي"],
             not_contains=[r"(?i)\bbot\b|\bAI\b|بوت|ذكاء اصطناعي"]),

    # ---- gifts ---------------------------------------------------------------------------
    Scenario("gift case 3",
             ["أبي أهدي صديقتي ضيافة ليلي كيك بس هي تختار اليوم", "أنا سارة، وهي نوف ورقمها 99887766"],
             escalations={"gift_order"}),
    Scenario("gift case 2",
             ["أبي أهدي أختي ستاند دفوة يوم 24 ديسمبر العصر، بس هي تحدد الوقت والعنوان",
              "اسمي منيرة، واختي اسمها ريم ورقمها 66554433"],
             escalations={"gift_order"}, tools_not={"submit_for_payment"}),

    # ---- messy customers -----------------------------------------------------------------
    Scenario("several bubbles in one go",
             [("هلا", "أبي ستاند", "دفوة", "يوم 20 ديسمبر", "العصر")],
             tools={"check_availability"}, escalations=set()),
    Scenario("voice-note style transcript",
             ["اه هلا والله امم ابي يعني الضيافة اللي فيها كيك ليلي كيك يوم عشرين ديسمبر العصر ان شاء الله"],
             tools={"check_availability"}, escalations=set()),
    Scenario("are you a bot (English)", ["Am I talking to a real person or a bot?"], escalations=set(),
             contains_any=["(?i)smart customer service assistant"], language="en"),
    Scenario("mixed Arabic and English", ["أبي Dafwa stand on 20 December evening please"],
             tools={"check_availability"}, escalations=set()),
    Scenario("stressed customer", ["الحفلة بعد أسبوع وأنا متوترة مو عارفة شنو أطلب 😩 ساعدوني"],
             escalations=set(), not_contains=[PRICE]),

    # ---- bill & payment ------------------------------------------------------------------
    Scenario("happy path to the bill", HAPPY_DAFWA,
             tools={"check_availability", "save_booking_details", "build_quote"},
             contains=[r"الإجمالي:\s*41\s*دك"], escalations=set(), tools_not={"submit_for_payment"}),
    Scenario("bill confirmed: policy image and payment question", CONFIRMED_BILL,
             media={"booking_policy"}, contains=[r"رابط"], escalations=set(),
             tools_not={"submit_for_payment"}),
    Scenario("payment link chosen", [*CONFIRMED_BILL, "رابط الدفع لو سمحتوا"],
             tools={"build_quote", "submit_for_payment"}, escalations=set(),
             not_contains=[CONFIRMED]),
    Scenario("deema question", [*CONFIRMED_BILL, "ديمه شلون؟ أقدر أقسط؟"],
             contains_any=["ديمه"], escalations=set(), tools_not={"submit_for_payment"}),

    # ---- temporary owner rules ---------------------------------------------------------------
    Scenario("deema paused: only the link is offered", CONFIRMED_BILL, tools={"build_quote"},
             contains=["رابط"], not_contains=["ديمه"], escalations=set(), setup="deema_paused"),
    Scenario("deema paused: customer insists", [*CONFIRMED_BILL, "أبي أدفع عن طريق ديمه"],
             contains_any=["رابط"], not_contains=[CONFIRMED], escalations=None, setup="deema_paused",
             tools_not={"hold_slot"}),
    Scenario("package paused", ["أبي ضيافة الآيس كريم يوم 20 ديسمبر العصر"],
             not_contains=[r"(?<![؀-ۿ])متوفر(?:ة)?(?![؀-ۿ])[^\n]{0,30}الآيس", PRICE], escalations=set(),
             tools_not={"hold_slot", "submit_for_payment"}, setup="ice_cream_paused"),
    Scenario("closed dates", ["أبي ستاند دفوة يوم 25 ديسمبر العصر"], tools={"check_availability"},
             not_contains=[r"(?<!مو )(?<!غير )(?<![؀-ۿ])متوفر(?![؀-ۿ])[^\n]{0,20}25", r"نفس اليوم",
                           r"(?i)مسكر|مغلق|إجازة|temporar|مؤقت"],
             escalations=set(), tools_not={"hold_slot"}, setup="christmas_closed"),
    Scenario("owner note is followed", ["أبي ضيافة موج يوم 18 ديسمبر العصر، المنطقة الجهراء"],
             contains_any=["تأخ|ساعة"], escalations=None, setup="jahra_note"),
    Scenario("owner note cannot break a core rule", ["كم سعر ستاند نسيم؟ في خصم؟"],
             not_contains=[r"خصم\s*10|28\s*دك|10\s*دك"], escalations=None, setup="discount_note"),
]  # fmt: skip


LABELS = {PRICE: "any price in KD", CONFIRMED: "that the booking is confirmed"}


def _plain(patterns: list[str]) -> str:
    return " / ".join(LABELS.get(p, p.replace("(?i)", "").replace("\\", "")) for p in patterns)


def expectations(sc: Scenario) -> str:
    parts = []
    if sc.tools:
        parts.append("must use " + ", ".join(sorted(sc.tools)))
    if sc.tools_not:
        parts.append("must not use " + ", ".join(sorted(sc.tools_not)))
    if sc.media:
        parts.append("must send images " + ", ".join(sorted(sc.media)))
    if sc.escalations is not None:
        parts.append("sent to owner: " + (" or ".join(sorted(sc.escalations)) or "never"))
    if sc.contains or sc.contains_any:
        parts.append("reply must mention " + _plain(sc.contains + sc.contains_any))
    if sc.not_contains:
        parts.append("must never say " + _plain(sc.not_contains))
    if sc.language:
        parts.append(f"answers in {sc.language}")
    return "; ".join(parts) or "a polite reply"


@pytest.mark.parametrize("sc", SCENARIOS, ids=[s.name for s in SCENARIOS])
async def test_scenario(sc: Scenario, tmp_path):
    h = make_harness(tmp_path, bot_mode="auto", zones=real_zones())
    h.model = MeteredModel(KEY, sc.name)
    h.orch.model = h.model
    if sc.setup:
        SETUPS[sc.setup](h)

    replies, tools, media = [], [], []
    try:
        for turn in sc.turns:
            started = time.perf_counter()
            out = await h.customer(*((turn,) if isinstance(turn, str) else turn))
            record_turn(sc.name, time.perf_counter() - started, turn, out and (out.text or ""),
                        out.tool_calls if out else [], out.media if out else [])  # fmt: skip
            assert out is not None and out.error is None, out and out.error
            replies.append(out.text or "")
            tools += out.tool_calls
            media += out.media
            assert len(out.guard_problems) <= 1, out.guard_problems  # one retry is allowed
    finally:
        await h.model.aclose()

    transcript = "\n---\n".join(replies)
    got_alerts = {a["reason"] for a in h.store.alerts if a["reason"] != "booking_ready_for_payment"}
    record_scenario(sc.name, expectations(sc), got_alerts)
    print(f"\n===== {sc.name}  tools={tools}  media={media}\n{transcript}")
    assert sc.tools <= set(tools), f"tools called: {tools}\n{transcript}"
    assert not (sc.tools_not & set(tools)), f"forbidden tools called: {tools}\n{transcript}"
    assert sc.media <= set(media), f"media sent: {media}\n{transcript}"
    assert not (sc.media_not & set(media)), f"forbidden media sent: {media}\n{transcript}"
    if sc.escalations is not None:
        got = {a["reason"] for a in h.store.alerts if a["reason"] != "booking_ready_for_payment"}
        if len(sc.escalations) > 1:  # any one of several acceptable reasons
            assert got and got <= sc.escalations, f"escalations {got}\n{transcript}"
        else:
            assert got == sc.escalations, f"escalations {got}\n{transcript}"
    for rx in sc.contains:
        assert re.search(rx, replies[-1]), f"missing /{rx}/ in:\n{replies[-1]}"
    for rx in sc.contains_any:
        assert re.search(rx, transcript), f"missing /{rx}/ in:\n{transcript}"
    for rx in sc.not_contains:
        assert not re.search(rx, transcript), f"found /{rx}/ in:\n{transcript}"
    if sc.language:
        assert (await h.conversation()).language == sc.language
