from decimal import Decimal

import pytest

from app.pricing.area_alias_data import AREA_ALIASES
from app.pricing.normalise import normalise_area
from tests.rules.conftest import SCHEMA, real_zones

needs_reference = pytest.mark.skipif(not SCHEMA.exists(), reason="docs/reference not cloned")


@pytest.mark.parametrize(
    ("text", "area", "fee"),
    [
        ("السالمية", "السالمية", "3"),
        ("سالمية", "السالمية", "3"),
        ("سالميه", "السالمية", "3"),
        ("Salmiya", "السالمية", "3"),
        ("salmiyah block 10", "السالمية", "3"),
        ("السالمية قطعة 5 شارع 12", "السالمية", "3"),
        ("الجهرا", "الجهراء", "3"),
        ("Mutlaa N1", "المطلاع N01", "5"),
        ("جنوب المطلاع", "جنوب المطلاع", "5"),
        ("ام الهيمان", "علي صباح السالم - أم الهيمان", "7"),
        ("Khiran", "الخيران", "10"),
        ("Jleeb", "جليب الشيوخ", "3"),
        ("العدان", "العدّان", "3"),
        ("صباح الأحمد 3", "صباح الأحمد 3", "7"),
    ],
)
@needs_reference
def test_found(matcher, text, area, fee):
    res = matcher.match(text)
    assert res.status == "found", res
    assert res.area == area and res.fee == Decimal(fee)


@needs_reference
def test_ambiguous_asks_which(matcher):
    res = matcher.match("صباح الأحمد")
    assert res.status == "ambiguous"
    assert len(res.candidates) == 6


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("مزرعة بالعبدلي", "non_residential"),
        ("مزارع الوفرة", "non_residential"),
        ("شاليه الخيران", "non_residential"),
        ("مخيم", "non_residential"),
        ("بر صباح الأحمد", "non_residential"),
        ("farm in wafra", "non_residential"),
        ("Dubai", "not_found"),
        ("", "empty"),
    ],
)
def test_unknown_escalates(matcher, text, reason):
    res = matcher.match(text)
    assert res.status == "unknown" and res.reason == reason
    assert res.to_tool_output()["escalate"] == "unknown_area"


@needs_reference
def test_every_zone_matches_itself_and_no_alias_collides(matcher):
    zones = real_zones()
    assert len(zones) == 131
    assert matcher.collisions() == {}
    for z in zones:
        assert matcher.match(z.area_name).area == z.area_name
        for alias in AREA_ALIASES[z.area_name]:
            assert matcher.match(alias).area == z.area_name, alias


def test_normalise():
    assert normalise_area("السالمية") == normalise_area("سالميه") == "سالميه"
    assert normalise_area("Al-Salmiyah") == normalise_area("salmiya")
    assert normalise_area("ٱلجَهْرَاء") == normalise_area("الجهرا")
    assert normalise_area("المطلاع N01") == "مطلاع n1"


def test_tool_output_fee_has_no_trailing_zeros(matcher):
    res = matcher.match("السالمية")
    assert res.to_tool_output()["fee"] == "3"
