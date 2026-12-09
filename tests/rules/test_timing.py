from datetime import time

import pytest

from app.booking.timing import check_requested_time, parse_times, windows_from_settings
from app.domain.enums import Slot
from app.seed.data import SETTINGS

W = windows_from_settings(SETTINGS)
M, E = Slot.MORNING, Slot.EVENING


@pytest.mark.parametrize(
    ("slot", "text", "expected"),
    [
        # Spec §11 boundaries
        (M, "06:29", "outside_window"),
        (M, "06:30", "inside_window"),
        (M, "08:30", "inside_window"),
        (M, "08:31", "outside_window"),
        (M, "11:00", "outside_window"),
        (E, "14:30", "inside_window"),
        (E, "18:30", "inside_window"),
        (E, "18:31", "outside_window"),
        (M, "full day", "outside_window"),
        (E, "طول اليوم", "outside_window"),
        # Arabic / colloquial
        (M, "٧:٣٠ الصبح", "inside_window"),
        (M, "سبع ونص", "inside_window"),
        (M, "الساعة 8", "inside_window"),
        (M, "8 وربع", "inside_window"),
        (M, "9 الا ربع", "outside_window"),
        (M, "6 الصبح", "outside_window"),
        (M, "11 AM", "outside_window"),
        (M, "12 الظهر", "outside_window"),
        (M, "الظهر", "outside_window"),
        (E, "4 العصر", "inside_window"),
        (E, "الساعة 5", "inside_window"),
        (E, "4 pm", "inside_window"),
        (E, "7 بالليل", "outside_window"),
        (E, "2", "outside_window"),
        (E, "من 3 الى 5", "inside_window"),
        (E, "بين 5 و 7", "outside_window"),
        (M, "7-8", "inside_window"),
        (M, "من الصبح لين الليل", "outside_window"),
        # needs a question, not a decision
        (M, "بدري", "unclear"),
        (E, "أي وقت", "unclear"),
        (E, "العصر", "unclear"),
    ],
)
def test_check_requested_time(slot, text, expected):
    assert check_requested_time(slot, text, W).status == expected


def test_morning_slot_small_hours_are_afternoon():
    assert parse_times("2", M) == (time(14, 0),)


def test_word_number_inside_another_word_is_ignored():
    assert parse_times("ستاند", M) == "unclear"


def test_tool_output_inside_has_phrase_and_preferred_time():
    out = check_requested_time(M, "7:30", W).to_tool_output("ar")
    assert out["status"] == "inside_window"
    assert out["preferred_time"] == "07:30"
    assert "السايق" in out["approved_phrase"]
    assert out["window"] == {
        "delivery_from": "06:30",
        "delivery_to": "08:30",
        "stays_until": "12:00",
    }


def test_tool_output_outside_escalates():
    out = check_requested_time(M, "11 AM", W).to_tool_output("en")
    assert out["escalate"] == "outside_window_time"
    assert "double-check" in out["approved_phrase"]
