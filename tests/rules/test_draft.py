from datetime import datetime

import pytest

from app.booking.draft import DraftService, normalise_phone
from app.catalog import Catalog
from app.domain.time import KUWAIT_TZ

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=KUWAIT_TZ)
ADDRESS = {
    "customer_name": "سلوى",
    "phone": "+96550000000",
    "date": "2026-12-20",
    "slot": "evening",
    "preferred_time": "16:00",
    "area": "السالمية",
    "block": "5",
    "street": "12",
    "house": "7",
    "floor": "أرضي",
    "notes": "",
}


@pytest.fixture
def svc(matcher):
    return DraftService(Catalog.from_seed(), matcher, clock=lambda: NOW)


@pytest.mark.parametrize(
    ("raw", "phone"),
    [
        ("50000000", "+96550000000"),
        ("+965 5000 0000", "+96550000000"),
        ("0096550000000", "+96550000000"),
        ("٥٠٠٠٠٠٠٠", "+96550000000"),
        ("+971501234567", "+971501234567"),
        ("123", None),
        ("10000000", None),
    ],
)
def test_phone(raw, phone):
    assert normalise_phone(raw) == phone


def test_happy_path_dafwa(svc):
    r = svc.save(
        {},
        {
            "package": "stand_dafwa",
            **ADDRESS,
            "phrases": ["مبروك التخرج"],
        },
    )
    assert r.rejected == [] and r.missing == [] and not r.escalate
    assert r.draft["delivery"]["fee"] == "3.000"  # str(Decimal) as stored; the bill prints 3
    assert r.draft["area"] == "السالمية"


@pytest.mark.parametrize("package", ["stand_dafwa", "stand_naseem"])
def test_stand_drinks_are_fixed(svc, package):
    # Client (2026-12-16): the customer does not choose the drinks
    r = svc.save({}, {"package": package, "drinks": ["كابتشينو"]})
    assert r.rejected == [{"field": "drinks", "reason": f"not_allowed_for_{package}"}]
    assert "drinks" not in r.missing


def test_name_and_notes_are_not_asked(svc):
    # the name comes from the WhatsApp profile; notes are optional
    address = {k: v for k, v in ADDRESS.items() if k not in ("customer_name", "notes")}
    r = svc.save({}, {"package": "stand_dafwa", **address, "phrases": ["x"]})
    assert r.missing == []


def test_missing_lists_what_to_ask(svc):
    r = svc.save({}, {"package": "lily_cake", "date": "2026-12-20"})
    assert {"slot", "preferred_time", "area", "cakes", "phrases", "circle_phrase"} <= set(r.missing)
    assert "stairs_wide" not in r.missing


def test_package_first(svc):
    r = svc.save({}, {"phrases": ["x"]})
    assert r.rejected == [{"field": "phrases", "reason": "choose_package_first"}]
    assert r.missing == ["package"]


def test_naseem_has_no_phrases(svc):
    r = svc.save({}, {"package": "stand_naseem", "phrases": ["x"]})
    assert r.rejected == [{"field": "phrases", "reason": "not_allowed_for_stand_naseem"}]


def test_phrase_limits(svc):
    assert (
        svc.save({}, {"package": "stand_dafwa", "phrases": list("abcdef")}).rejected[0]["reason"]
        == "max_5_phrases"
    )
    r = svc.save({}, {"package": "diyafa_mawj", "phrase": "ألف مبروك يا أحلى خريجة"})
    assert r.rejected[0]["reason"] == "max_4_words"


def test_cakes(svc):
    assert (
        svc.save({}, {"package": "lily_cake", "cakes": ["cheesecake"]}).rejected[0]["reason"]
        == "choose_2_cakes"
    )
    assert (
        svc.save({}, {"package": "lily_cake", "cakes": ["cheesecake", "pizza"]})
        .rejected[0]["reason"]
        .startswith("cake_options")
    )
    assert (
        svc.save({}, {"package": "lily_cake", "cakes": ["cheesecake", "tiramisu"]}).rejected == []
    )


def test_dates(svc):
    assert svc.save({}, {"date": "2026-12-03"}).rejected[0]["reason"] == "date_in_past"
    assert svc.save({}, {"date": "20/12/2026"}).rejected[0]["reason"] == "use_YYYY-MM-DD"
    assert (
        svc.save({}, {"slot": "afternoon"}).rejected[0]["reason"]
        == "slot_must_be_morning_or_evening"
    )


def test_ice_cream_upper_floor_is_rejected(svc):
    r = svc.save({}, {"package": "ice_cream", "floor": "الدور الثاني", "stairs_wide": True})
    assert {"field": "floor", "reason": "ice_cream_ground_floor_only"} in r.rejected
    assert "floor" not in r.draft and "floor" in r.missing


def test_upper_floor_needs_stairs_then_owner(svc):
    r = svc.save({}, {"package": "diyafa_rose", "floor": 2})
    assert "stairs_wide" in r.missing and not r.escalate
    r = svc.save(r.draft, {"stairs_wide": False})
    assert r.escalate == ["stairs_check"]
    r = svc.save(r.draft, {"stairs_wide": True})
    assert "stairs_wide" not in r.missing and not r.escalate


def test_area_unknown_and_ambiguous(svc):
    r = svc.save({}, {"package": "lily_cake", "area": "مزرعة بالوفرة"})
    assert r.escalate == ["unknown_area"] and "area" in r.missing and "delivery" not in r.draft
    r = svc.save({}, {"area": "صباح الأحمد"})
    assert r.rejected[0]["reason"].startswith("ambiguous_area")


def test_addons(svc):
    ok = svc.save({}, {"package": "stand_dafwa", "addons": [{"key": "cups_30"}]})
    assert ok.rejected == [] and ok.draft["addons"] == [{"key": "cups_30", "qty": 1}]
    bad = svc.save({}, {"package": "stand_naseem", "addons": [{"key": "cups_30"}]})
    assert bad.rejected[0]["reason"] == "cups_30: not_available_for_stand_naseem"
    tray = svc.save({}, {"package": "diyafa_mawj", "addons": [{"key": "tray_chocolate"}]})
    assert tray.rejected[0]["reason"] == "tray_chocolate: set trays instead"
    hostess = svc.save({}, {"package": "lily_cake", "addons": [{"key": "hostess"}]})
    assert hostess.escalate == ["hostess_request"]


def test_ice_cream_extra_biscuits_need_flavour_split(svc):
    r = svc.save({}, {"package": "ice_cream", "addons": [{"key": "ice_cream_biscuits_20"}]})
    assert "flavour_split" in r.missing
    r = svc.save(r.draft, {"flavour_split": "2_vanilla_1_chocolate"})
    assert "flavour_split" not in r.missing


def test_trays_saved_and_checked(svc):
    trays = [
        {"type": "chocolate", "supplier": "nobles"},
        {"type": "savory", "supplier": "arkan", "item": "grape_leaves"},
    ]
    assert svc.save({}, {"package": "diyafa_rose", "trays": trays}).rejected == []
    r = svc.save({}, {"package": "diyafa_rose", "trays": trays[:1]})
    assert r.rejected[0]["reason"] == "missing_savory_tray"


def test_switching_package_drops_fields_that_no_longer_apply(svc):
    r = svc.save({}, {"package": "stand_dafwa", "phrases": ["x"], "addons": [{"key": "cups_30"}]})
    r = svc.save(r.draft, {"package": "stand_naseem"})
    assert "phrases" not in r.draft and r.draft["addons"] == []


def test_tawziat_escalates(svc):
    assert svc.save({}, {"package": "stand_tawziat"}).escalate == ["tawziat_request"]


def test_gift_escalates_only_when_gift_details_complete(svc):
    r = svc.save({}, {"package": "lily_cake", "is_gift": True, "sender_name": "منى"})
    assert not r.escalate and "recipient_phone" in r.missing
    r = svc.save(r.draft, {"recipient_name": "سارة", "recipient_phone": "60000000", "gift_case": 3})
    assert r.escalate == ["gift_order"]


def test_unknown_field(svc):
    assert svc.save({}, {"favourite_colour": "purple"}).rejected == [
        {"field": "favourite_colour", "reason": "unknown_field"}
    ]


def test_diyafa_drinks_default_to_coffee_and_tea(svc):
    # 1 coffee + 1 tea is what the package includes: the bot must not ask about it
    r = svc.save({}, {"package": "diyafa_rose"})
    assert r.draft["drink_swap"] == "1_coffee_1_tea" and "drink_swap" not in r.missing
    r = svc.save(r.draft, {"drink_swap": "2_coffee"})
    assert r.draft["drink_swap"] == "2_coffee"
    r = svc.save(r.draft, {"package": "diyafa_mawj"})
    assert r.draft["drink_swap"] == "2_coffee"  # a choice the customer made is kept
