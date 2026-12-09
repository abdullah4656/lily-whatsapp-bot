import pytest

from app.booking.trays import TrayError, tray_addons, validate_tray
from app.catalog import Catalog

CAT = Catalog.from_seed()
MAWJ, ROSE = CAT.package("diyafa_mawj"), CAT.package("diyafa_rose")


def t(kind, supplier, **kw):
    return {"type": kind, "supplier": supplier, **kw}


CHOC, SWEETS, SAVORY = (
    t("chocolate", "nobles"),
    t("sweets", "house_28"),
    t("savory", "arkan", item="savory"),
)


def test_defaults_cost_nothing():
    assert tray_addons(MAWJ, [CHOC, SWEETS, SAVORY]) == []
    assert tray_addons(ROSE, [CHOC, SAVORY]) == []


def test_extras_and_swaps():
    assert tray_addons(MAWJ, [CHOC, SWEETS, SAVORY, CHOC]) == ["tray_chocolate"]
    assert tray_addons(MAWJ, [CHOC, SWEETS, SWEETS]) == ["swap_savory_to_sweets"]
    assert tray_addons(MAWJ, [CHOC, CHOC, SAVORY]) == ["swap_to_chocolate"]  # sweets → chocolate
    assert tray_addons(ROSE, [CHOC, CHOC]) == ["swap_to_chocolate"]  # savory → chocolate
    # the cheaper pairing is used: savory→sweets free + extra chocolate
    assert sorted(tray_addons(MAWJ, [CHOC, CHOC, SWEETS, SWEETS])) == [
        "swap_savory_to_sweets",
        "tray_chocolate",
    ]


def test_limits():
    with pytest.raises(TrayError, match="max_5_trays"):
        tray_addons(MAWJ, [CHOC] * 6)
    with pytest.raises(TrayError, match="max_3_trays"):
        tray_addons(ROSE, [CHOC, SAVORY, CHOC, CHOC])
    with pytest.raises(TrayError, match="missing_savory_tray"):
        tray_addons(ROSE, [CHOC])  # no empty / partial packages
    with pytest.raises(TrayError, match="swap_from_chocolate_not_offered"):
        tray_addons(ROSE, [SAVORY, SAVORY])
    with pytest.raises(TrayError, match="package_has_no_trays"):
        tray_addons(CAT.package("lily_cake"), [CHOC])


@pytest.mark.parametrize(
    ("tray", "reason"),
    [
        (t("chocolate", "house_28"), "supplier_not_available_for_chocolate"),
        (t("chocolate", ["nobles", "milagro"]), "one_supplier_per_tray"),
        (t("chocolate", "la_mer", choices=["a", "b"]), "choose_exactly_4"),
        (t("chocolate", "chocolate_and_more", choices=["a", "b", "c"]), "choose_exactly_2"),
        (t("savory", "arkan", item="kebab"), "arkan_item_must_be_savory_or_grape_leaves"),
        (t("drinks", "nobles"), "unknown_tray_type"),
    ],
)
def test_invalid_trays(tray, reason):
    assert validate_tray(MAWJ, tray) == reason


def test_valid_choose_tray():
    assert validate_tray(MAWJ, t("chocolate", "la_mer", choices=list("abcd"))) is None
    assert validate_tray(MAWJ, t("savory", "arkan", item="grape_leaves")) is None
