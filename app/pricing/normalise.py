"""Text normalisation for area matching (spec §4.4)."""

from __future__ import annotations

import re

_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_LETTERS = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي", "ـ": ""}
)


def normalise_area(text: str) -> str:
    """Arabic: strip diacritics/tatweel, unify alef/ta marbuta/ya, drop the article ال.
    English: lowercase, drop al-/el-, punctuation, final 'h' of -ah/-eh/-iyah, unify 'ee'→'i', 'oo'/'ou'→'u'.
    Digits: Arabic-Indic → ASCII, leading zeros dropped (N01 → n1)."""
    t = _DIACRITICS.sub("", text).translate(_ARABIC_DIGITS).translate(_LETTERS).lower()
    t = re.sub(r"[\-_'’`.,،/()]+", " ", t)
    words = []
    for w in t.split():
        if re.fullmatch(r"[؀-ۿ]+", w):
            if w.startswith("ال") and len(w) > 3:
                w = w[2:]
            elif w.startswith("وال") and len(w) > 4:
                w = w[3:]
            w = re.sub(r"اء$", "ا", w)
        else:
            if w in ("al", "el"):
                continue
            w = (
                re.sub(r"^(?:al|el)(?=[a-z]{3,})", "", w)
                if w.startswith(("al", "el")) and len(w) > 6
                else w
            )
            w = re.sub(r"(?<=[a-z])(?:ah|eh)$", "a", w)
            w = w.replace("ee", "i").replace("oo", "u").replace("ou", "u")
            w = re.sub(r"([a-z])0+(\d)", r"\1\2", w)
            w = re.sub(r"^0+(\d)", r"\1", w)
        words.append(w)
    return " ".join(words)
