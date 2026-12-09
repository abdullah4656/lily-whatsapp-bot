from app.domain.enums import EscalationReason
from app.seed.data import ADDONS, CATALOG, EXPECTED_PRICES, MEDIA, SETTINGS

EXPECTED_KEYS = {
    "stand_naseem",
    "stand_dafwa",
    "lily_cake",
    "ice_cream",
    "diyafa_mawj",
    "diyafa_rose",
    "stand_tawziat",
}


def test_catalog_keys_and_rules():
    by_key = {c["key"]: c for c in CATALOG}
    assert set(by_key) == EXPECTED_KEYS
    assert by_key["ice_cream"]["floor_rule"] == "ground_only"
    assert all(c["floor_rule"] == "wide_stairs" for k, c in by_key.items() if k != "ice_cream")
    assert [k for k, c in by_key.items() if not c["auto_bookable"]] == ["stand_tawziat"]
    assert by_key["stand_naseem"]["rules"]["phrases_allowed"] is False
    assert by_key["diyafa_mawj"]["rules"]["max_trays"] == 5
    assert by_key["diyafa_rose"]["rules"]["max_trays"] == 3


def test_extra_cups_differ_per_package():
    applies = {a["key"]: set(a["applies_to"]) for a in ADDONS}
    assert applies["cups_10"] == {"stand_naseem", "stand_dafwa"}
    assert applies["cups_20"] == {"stand_naseem", "stand_dafwa"}
    assert applies["cups_30"] == {"stand_dafwa"}


def test_addons_reference_known_packages():
    for a in ADDONS:
        assert set(a["applies_to"]) <= EXPECTED_KEYS, a["key"]
    assert next(a for a in ADDONS if a["key"] == "hostess")["escalate"] is True


def test_every_package_and_addon_has_an_expected_price():
    assert set(EXPECTED_PRICES) == EXPECTED_KEYS | {a["key"] for a in ADDONS}


def test_detail_media_exist():
    media_ids = {m["id"] for m in MEDIA}
    for c in CATALOG:
        assert c["detail_media_id"] in media_ids


def test_settings():
    assert SETTINGS["owner_alert_reminder_minutes"] == 15
    assert SETTINGS["bot_mode"] == "draft"
    assert SETTINGS["payment_link_mode"] == "owner_sends"
    assert set(SETTINGS["delivery_fee_variants"]) == {"3", "5", "7", "10"}
    assert "capacity" not in SETTINGS and "min_notice_hours" not in SETTINGS


def test_blocking_reasons():
    non_blocking = {r for r in EscalationReason if not r.is_blocking}
    assert non_blocking == {
        EscalationReason.BOOKING_READY_FOR_PAYMENT,
        EscalationReason.PAYMENT_PROOF_RECEIVED,
    }
    assert sum(r.is_blocking for r in EscalationReason) == 13
