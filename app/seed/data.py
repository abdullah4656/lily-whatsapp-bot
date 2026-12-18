"""Seed data for schema bot (spec §3.3, §14.7, §14.14).

Prices are NOT stored in the database: Shopify is the source of truth.
EXPECTED_PRICES is used only to verify what Shopify returns and to feed the fake Shopify client.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.repositories.fake_booking import DAFWA_SHOPIFY_ID, NASEEM_SHOPIFY_ID

# ---------------------------------------------------------------------------
# Required fields (§4.5). Common to every package; per-package extras below.
# ---------------------------------------------------------------------------
# Client (2026-12-16): the booking form asks date, period, hour, address and phrases only.
# The name comes from the WhatsApp profile; notes are optional (saved when the customer gives them).
COMMON_FIELDS: list[str] = [
    "phone",
    "date",
    "slot",
    "preferred_time",
    "area",
    "block",
    "street",
    "house",
    "floor",
    "stairs_wide",  # only asked when floor is not ground
]
GIFT_FIELDS: list[str] = ["sender_name", "recipient_name", "recipient_phone", "gift_case"]

# ---------------------------------------------------------------------------
# Catalog (§3.3). product_id = public.products.id, from the live products export (2026-12-06).
# ---------------------------------------------------------------------------
CATALOG: list[dict[str, Any]] = [
    {
        "key": "stand_naseem",
        "product_id": "product-8811194548421",
        "name_ar": "ستاند نسيم",
        "name_en": "Stand Naseem",
        "shopify_product_id": NASEEM_SHOPIFY_ID,
        "floor_rule": "wide_stairs",
        "auto_bookable": True,
        "detail_media_id": "stand_naseem_details",
        # the drinks are set by Lily Service, the customer does not choose them
        "required_fields": COMMON_FIELDS,
        "rules": {
            "contents": "4 cold drinks (8L, set by Lily Service), 20 cups, stand + 180cm mirror (fixed)",
            "phrases_allowed": False,
            "extras": "cold cups only",
            "linked_with": "stand_dafwa",
        },
        "sort_order": 1,
    },
    {
        "key": "stand_dafwa",
        "product_id": "product-8811194319045",
        "name_ar": "ستاند دفوة",
        "name_en": "Stand Dafwa",
        "shopify_product_id": DAFWA_SHOPIFY_ID,
        "floor_rule": "wide_stairs",
        "auto_bookable": True,
        "detail_media_id": "stand_dafwa_details",
        # Client (2026-12-16): fixed drinks, the customer does not choose them
        "required_fields": COMMON_FIELDS + ["phrases"],
        "rules": {
            "contents": "4 thermoses x 2L = 8L (about 60 cups), 20 cups included",
            "drinks_fixed": ["كرك", "سبانش لاتيه", "كاسترد", "هوت شوكليت"],
            "own_cups_allowed": True,
            "max_phrases": 5,
            "cards_total": 20,
            "linked_with": "stand_naseem",
        },
        "sort_order": 2,
    },
    {
        "key": "lily_cake",
        "product_id": "product-8811192189125",
        "name_ar": "ضيافة ليلي كيك",
        "name_en": "Lily Cake Catering",
        "shopify_product_id": "8811192189125",
        "floor_rule": "wide_stairs",
        "auto_bookable": True,
        "detail_media_id": "lily_cake_details",
        "required_fields": COMMON_FIELDS + ["cakes", "phrases", "circle_phrase"],
        "rules": {
            "contents": "4L Arabic coffee, 2 large cakes, 20 plates/spoons/cups, 20 cards + 1 circle phrase",
            "cakes_choose": 2,
            "cake_options": ["cheesecake", "tiramisu", "saffron"],
            "popular_cakes": ["cheesecake", "tiramisu"],
            "max_phrases": 5,
            "cards_total": 20,
            "circle_phrases": 1,
            "note": "coffee machine model may vary",
        },
        "sort_order": 3,
    },
    {
        "key": "ice_cream",
        "product_id": "new-product",
        "name_ar": "ضيافة الآيس كريم",
        "name_en": "Ice Cream Catering",
        "shopify_product_id": "8845178962117",
        "floor_rule": "ground_only",
        "auto_bookable": True,
        "detail_media_id": "ice_cream_details",
        "required_fields": COMMON_FIELDS + ["flavour_split"],
        "rules": {
            "contents": "40 biscuits (approx. 40-45: 4 waffle cones + 16 triangular cones)",
            "ground_floor_only": True,
            "extra_biscuits_flavour_split": ["2 vanilla + 1 chocolate", "1 vanilla + 2 chocolate"],
        },
        "sort_order": 4,
    },
    {
        "key": "diyafa_mawj",
        "product_id": "product-8811191468229",
        "name_ar": "ضيافة موج",
        "name_en": "Diyafa Mawj",
        "shopify_product_id": "8811191468229",
        "floor_rule": "wide_stairs",
        "auto_bookable": True,
        "detail_media_id": "diyafa_mawj_details",
        "required_fields": COMMON_FIELDS + ["trays", "phrase", "drink_swap"],
        "rules": {
            "contents": "purple tray, 15-18 persons, 3 trays (chocolate, arabic sweets, savory), 1.5L coffee + 1.5L tea",
            "default_trays": ["chocolate", "sweets", "savory"],
            "max_trays": 5,
            "phrase_max_words": 4,
            "drink_swap": "2 coffee or 2 tea instead of 1+1 (free); no 3rd flask",
            "no_cutlery": True,
        },
        "sort_order": 5,
    },
    {
        "key": "diyafa_rose",
        "product_id": "product-8810741563589",
        "name_ar": "ضيافة الورد",
        "name_en": "Diyafa Rose",
        "shopify_product_id": "8810741563589",
        "floor_rule": "wide_stairs",
        "auto_bookable": True,
        "detail_media_id": "diyafa_rose_details",
        "required_fields": COMMON_FIELDS + ["trays", "frame_phrase_or_image", "drink_swap"],
        "rules": {
            "contents": "beige tray, 10-12 persons, 2 trays (chocolate, savory), 1L coffee + 1L tea",
            "default_trays": ["chocolate", "savory"],
            "max_trays": 3,
            "frame_customizable": True,
            "drink_swap": "2 coffee or 2 tea instead of 1+1 (free); no 3rd flask",
            "no_cutlery": True,
        },
        "sort_order": 6,
    },
    {
        "key": "stand_tawziat",
        "product_id": "product-8811195007173",
        "name_ar": "ستاند توزيعات",
        "name_en": "Stand Tawziat",
        "shopify_product_id": "8811195007173",
        "floor_rule": "wide_stairs",
        "auto_bookable": False,
        "detail_media_id": "tawziat_details",
        "required_fields": COMMON_FIELDS,
        "rules": {"always_owner": True, "only_if_asked_by_name": True},
        "sort_order": 7,
    },
]

DIYAFA_SUPPLIERS: dict[str, Any] = {
    "chocolate": {
        "nobles": {"mode": "fixed", "count": 2, "media_id": "choc_nobles"},
        "milagro": {"mode": "fixed", "count": 2, "media_id": "choc_milagro"},
        "la_mer": {"mode": "choose", "count": 4, "media_id": "choc_lamer"},
        "chocolate_and_more": {"mode": "choose", "count": 2, "media_id": "choc_and_more"},
    },
    "sweets": {
        "house_28": {"item": "buqsha", "media_id": "sweets_house28_host"},
        "host": {"item": "ghorayeba", "media_id": "sweets_house28_host"},
    },
    "savory": {
        "la_mer": {"item": "mixed savory", "media_id": "savory_lamer"},
        "arkan": {"item": "savory OR 100 grape leaves", "media_id": "savory_arkan"},
    },
    "popular_only_if_asked": {"chocolate": "nobles", "sweets": "house_28", "savory": "arkan"},
    "one_supplier_per_tray": True,
}
for _pkg in CATALOG:
    if _pkg["key"] in ("diyafa_mawj", "diyafa_rose"):
        _pkg["rules"]["suppliers"] = DIYAFA_SUPPLIERS

ALL_PACKAGES = [p["key"] for p in CATALOG]
DIYAFA = ["diyafa_mawj", "diyafa_rose"]

# ---------------------------------------------------------------------------
# Add-ons. shopify_variant_id None → [TODO] map from Shopify in Phase 2; if Shopify has no
# variant, it becomes [TODO-CLIENT: create variant].
# Extra cups differ per package (§14.14): Naseem +10/+20 only, Dafwa +10/+20/+30.
# ---------------------------------------------------------------------------
ADDONS: list[dict[str, Any]] = [
    {
        "key": "cups_10",
        "applies_to": ["stand_naseem", "stand_dafwa"],
        "name_ar": "إضافة 10 أكواب",
        "name_en": "+10 cups",
        "max_qty": 1,
        "escalate": False,
    },
    {
        "key": "cups_20",
        "applies_to": ["stand_naseem", "stand_dafwa"],
        "name_ar": "إضافة 20 كوب",
        "name_en": "+20 cups",
        "max_qty": 1,
        "escalate": False,
    },
    {
        "key": "cups_30",
        "applies_to": ["stand_dafwa"],
        "name_ar": "إضافة 30 كوب",
        "name_en": "+30 cups",
        "max_qty": 1,
        "escalate": False,
    },
    {
        "key": "cake_plates_10",
        "applies_to": ["lily_cake"],
        "name_ar": "إضافة 10 صحون وملاعق وأكواب",
        "name_en": "+10 plates/spoons/cups",
        "max_qty": 1,
        "escalate": False,
    },
    {
        "key": "cake_plates_20",
        "applies_to": ["lily_cake"],
        "name_ar": "إضافة 20 صحن وملعقة وكوب",
        "name_en": "+20 plates/spoons/cups",
        "max_qty": 1,
        "escalate": False,
    },
    {
        "key": "ice_cream_biscuits_20",
        "applies_to": ["ice_cream"],
        "name_ar": "إضافة 20 بسكوت مع 3 لتر",
        "name_en": "+20 biscuits with 3L",
        "max_qty": 1,
        "escalate": False,
        "notes": "ask flavour split",
    },
    {
        "key": "tray_chocolate",
        "applies_to": DIYAFA,
        "name_ar": "صينية نص كيلو حلو كاكاو",
        "name_en": "Chocolate tray (0.5kg)",
        "max_qty": None,
        "escalate": False,
        "notes": "respect package max_trays",
    },
    {
        "key": "tray_sweets",
        "applies_to": DIYAFA,
        "name_ar": "صينية نص كيلو حلو عربي",
        "name_en": "Arabic sweets tray (0.5kg)",
        "max_qty": None,
        "escalate": False,
        "notes": "respect package max_trays",
    },
    {
        "key": "tray_savory",
        "applies_to": DIYAFA,
        "name_ar": "صينية موالح (4 درازن) / ورق عنب (100 حبة)",
        "name_en": "Savory tray / 100 grape leaves",
        "max_qty": None,
        "escalate": False,
        "notes": "respect package max_trays",
    },
    {
        "key": "swap_to_chocolate",
        "applies_to": DIYAFA,
        "name_ar": "تبديل صينية إلى حلو كاكاو",
        "name_en": "Swap a tray to chocolate",
        "max_qty": None,
        "escalate": False,
    },
    {
        "key": "swap_savory_to_sweets",
        "applies_to": DIYAFA,
        "name_ar": "تبديل موالح إلى حلو عربي",
        "name_en": "Swap savory to sweets (free)",
        "max_qty": None,
        "escalate": False,
        "notes": "free: no Shopify variant needed",
    },
    {
        "key": "hostess",
        "applies_to": ALL_PACKAGES,
        "name_ar": "عاملة ضيافة",
        "name_en": "Hospitality hostess",
        "max_qty": 1,
        "escalate": True,
        "notes": "serves 1 or 2 packages ordered together; always owner",
    },
]
for _a in ADDONS:
    _a.setdefault("shopify_variant_id", None)
    _a.setdefault("notes", None)

# Expected prices (KWD), only to verify Shopify (§3.3). Keys: catalog / add-on keys.
EXPECTED_PRICES: dict[str, Decimal] = {
    "stand_naseem": Decimal("38"),
    "stand_dafwa": Decimal("38"),
    "lily_cake": Decimal("65"),
    "ice_cream": Decimal("45"),
    "diyafa_mawj": Decimal("60"),
    "diyafa_rose": Decimal("47"),
    "stand_tawziat": Decimal("28"),
    "cups_10": Decimal("2"),
    "cups_20": Decimal("4"),
    "cups_30": Decimal("6"),
    "cake_plates_10": Decimal("3"),
    "cake_plates_20": Decimal("5"),
    "ice_cream_biscuits_20": Decimal("5"),
    "tray_chocolate": Decimal("16"),
    "tray_sweets": Decimal("12"),
    "tray_savory": Decimal("12"),
    "swap_to_chocolate": Decimal("5"),
    "swap_savory_to_sweets": Decimal("0"),
    "hostess": Decimal("15"),
}


def fake_variant_id(key: str) -> str:
    """Stable fake Shopify variant id used until real variant ids are mapped."""
    return f"fake-variant-{key}"


def fake_shopify_prices() -> dict[str, Decimal]:
    return {fake_variant_id(k): v for k, v in EXPECTED_PRICES.items()}


# ---------------------------------------------------------------------------
# Settings (§3.3 + §14.7). 24h rule and capacity 2 are NOT settings (they live in SQL).
# ---------------------------------------------------------------------------
SETTINGS: dict[str, Any] = {
    "morning_window": {"start": "06:30", "end": "08:30", "ends_at": "12:00"},
    "evening_window": {"start": "14:30", "end": "18:30", "ends_at": "23:00"},
    "soft_hold_minutes": 60,
    "payment_hold_minutes": 120,
    "payment_reminder_minutes": 90,
    "owner_alert_reminder_minutes": 15,
    "debounce_seconds": 6,
    "history_messages": 25,
    "max_tool_calls_per_turn": 8,
    "bot_mode": "draft",  # draft | auto
    "payment_link_mode": "owner_sends",  # owner_sends | bot_sends  [CLIENT DECISION]
    # Client (2026-12-08): Deema splits the total into 4 instalments; the bill shows one instalment.
    "deema_formula": {"installments": 4},
    "ai_disclosure_policy": "dont_volunteer_dont_deny",  # [CLIENT DECISION]
    "model_main": "claude-sonnet-5-5",
    "model_light": "claude-haiku-5-5",
    # second pass that cuts sentences the customer did not ask for (app/ai/editor.py)
    "reply_editor": True,
    # Effort for the main model (low | medium | high). Low suits chat; raise only if the
    # Phase 8 conversation tests show a quality gain.
    "model_effort": "low",
    # From cart-v.js DELIVERY_VARIANTS (fee KWD → Shopify variant id)
    "delivery_fee_variants": {
        "3": "46164475936965",
        "5": "46164477182149",
        "7": "46164478951621",
        "10": "46164481343685",
    },
}

# ---------------------------------------------------------------------------
# Media (§3.3, §14.5). Files live in MEDIA_DIR on the VPS.
# ---------------------------------------------------------------------------
MEDIA: list[dict[str, Any]] = [
    {"id": "general_prices", "file_name": "general_prices.jpg", "caption_ar": None},
    {"id": "booking_policy", "file_name": "booking_policy.jpg", "caption_ar": None},
    {"id": "diyafa_mawj_details", "file_name": "diyafa_mawj_details.jpg", "caption_ar": None},
    {"id": "diyafa_rose_details", "file_name": "diyafa_rose_details.jpg", "caption_ar": None},
    {"id": "stand_dafwa_details", "file_name": "stand_dafwa_details.jpg", "caption_ar": None},
    {"id": "stand_naseem_details", "file_name": "stand_naseem_details.jpg", "caption_ar": None},
    {"id": "lily_cake_details", "file_name": "lily_cake_details.jpg", "caption_ar": None},
    {
        "id": "lily_cake_circle_phrase",
        "file_name": "lily_cake_circle_phrase.jpg",
        "caption_ar": None,
    },
    {"id": "lily_cake_card_phrase", "file_name": "lily_cake_card_phrase.jpg", "caption_ar": None},
    {"id": "ice_cream_details", "file_name": "ice_cream_details.jpg", "caption_ar": None},
    {"id": "tawziat_details", "file_name": "tawziat_details.jpg", "caption_ar": None},
    {"id": "choc_nobles", "file_name": "choc_nobles.jpg", "caption_ar": None},
    {"id": "choc_milagro", "file_name": "choc_milagro.jpg", "caption_ar": None},
    {"id": "choc_lamer", "file_name": "choc_lamer.jpg", "caption_ar": None},
    {"id": "choc_and_more", "file_name": "choc_and_more.jpg", "caption_ar": None},
    {"id": "sweets_house28_host", "file_name": "sweets_house28_host.jpg", "caption_ar": None},
    {"id": "savory_arkan", "file_name": "savory_arkan.jpg", "caption_ar": None},
    {"id": "arkan_grape_leaves", "file_name": "arkan_grape_leaves.jpg", "caption_ar": None},
    {"id": "savory_lamer", "file_name": "savory_lamer.jpg", "caption_ar": None},
    {
        "id": "vendors_overview",
        "file_name": "vendors_overview.jpg",
        "caption_ar": None,
        "note": "cut from Diyafa_Mawj_Details (client to confirm)",
    },
    {
        "id": "ice_cream_phrase_zoom",
        "file_name": "ice_cream_phrase_zoom.jpg",
        "caption_ar": None,
        "note": "client photo Ice_Cream_Phrase_Location",
    },
    {
        "id": "dafwa_phrase_zoom",
        "file_name": "dafwa_phrase_zoom.jpg",
        "caption_ar": None,
        "note": "cut from Stand_Dafwa_Details (client to confirm)",
    },
]
for _m in MEDIA:
    _m["mime"] = "image/png" if _m["file_name"].endswith(".png") else "image/jpeg"
    _m.setdefault("note", None)
