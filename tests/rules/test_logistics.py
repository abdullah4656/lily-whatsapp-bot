import pytest

from app.booking.logistics import check_logistics, is_ground_floor
from app.catalog import Catalog

CAT = Catalog.from_seed()


@pytest.mark.parametrize(
    ("floor", "ground"),
    [
        (0, True),
        ("أرضي", True),
        ("الدور الأرضي", True),
        ("ground", True),
        ("G", True),
        (2, False),
        ("الدور الثاني", False),
        ("2nd floor", False),
        ("سرداب", False),
        ("-1", False),
        (None, None),
        ("", None),
        ("مدري", None),
    ],
)
def test_is_ground_floor(floor, ground):
    assert is_ground_floor(floor) is ground


@pytest.mark.parametrize(
    ("package", "floor", "stairs", "status"),
    [
        ("ice_cream", 0, None, "ok"),
        ("ice_cream", 2, True, "ground_only"),  # even with wide stairs / a lift
        ("ice_cream", "سرداب", True, "ground_only"),
        ("diyafa_mawj", 0, None, "ok"),
        ("diyafa_mawj", 2, True, "ok"),
        ("diyafa_mawj", 2, False, "needs_owner"),
        ("stand_dafwa", "الدور الثاني", None, "ask_stairs"),
        ("lily_cake", "مدري", None, "ask_floor"),
    ],
)
def test_check_logistics(package, floor, stairs, status):
    res = check_logistics(CAT, package, floor, stairs)
    assert res.status == status
    assert res.escalate_reason == ("stairs_check" if status == "needs_owner" else None)
