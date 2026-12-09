"""Business images: the client's files (docs/client/media) → the bot's media folder, named as
app/seed/data.py MEDIA expects. Re-run whenever the client sends a new version.

    uv run --with pillow python scripts/prepare_media.py [--out media]

Two images are cut from the client's own pictures (the client had asked the AI to crop them):
  dafwa_phrase_zoom  ← Stand_Dafwa_Details: the two photos of phrase cards on the cups
  vendors_overview   ← Diyafa_Mawj_Details: the "الحلو والموالح من اختياركم" block (all 7 shops)
Every output is a JPEG under WhatsApp's 5 MB image limit.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs/client/media"
sys.path.insert(0, str(ROOT))
from app.seed.data import MEDIA  # noqa: E402

# client file name (spaces / double ".jpg" are cleaned before matching) → media id
COPY = {
    "General_Packages_Prices": "general_prices",
    "Booking_Policy": "booking_policy",
    "Diyafa_Mawj_Details": "diyafa_mawj_details",
    "Diyafa_Rose_Details": "diyafa_rose_details",
    "Stand_Dafwa_Details": "stand_dafwa_details",
    "Stand_Naseem_Details": "stand_naseem_details",
    "Lily_Cake_Catering_Details": "lily_cake_details",
    "Lily_Cake_Circle_Phrase_Location": "lily_cake_circle_phrase",
    "Lily_Cake_Phrase_Card_Location": "lily_cake_card_phrase",
    "Ice_Cream_Catering_Details": "ice_cream_details",
    "Ice_Cream_Phrase_Location": "ice_cream_phrase_zoom",
    "Tawziat_Stand_Details": "tawziat_details",
    "Nobles_Fixed_Mix": "choc_nobles",
    "Milagro_Fixed_Mix": "choc_milagro",
    "La_Mer_Choose_4": "choc_lamer",
    "Chocolate_And_More_Choose_2": "choc_and_more",
    "Arabic_Sweets_Options": "sweets_house28_host",
    "Arkan_Savory_Example": "savory_arkan",
    "Arkan_Grape_Leaves": "arkan_grape_leaves",
    "La_Mer_Savory_Example": "savory_lamer",
}
# media id ← (client file, crop box in pixels: left, top, right, bottom)
CROP = {
    "dafwa_phrase_zoom": ("Stand_Dafwa_Details", (20, 1081, 432, 1886)),
    "vendors_overview": ("Diyafa_Mawj_Details", (71, 1115, 1123, 1820)),
}
WHATSAPP_IMAGE_LIMIT = 5 * 1024 * 1024


def clean(name: str) -> str:
    stem = name.strip()
    while stem.lower().endswith((".jpg", ".jpeg", ".png")):
        stem = stem.rsplit(".", 1)[0].strip()
    return stem


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "media"))
    out = Path(ap.parse_args().out)
    out.mkdir(parents=True, exist_ok=True)
    files = {clean(p.name): p for p in SRC.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png")}
    names = {m["id"]: m["file_name"] for m in MEDIA}
    done = {}
    for stem, media_id in COPY.items():
        if stem in files:
            target = out / names[media_id]
            if files[stem].suffix.lower() in (".jpg", ".jpeg") and target.suffix == ".jpg":
                shutil.copyfile(files[stem], target)
            else:
                Image.open(files[stem]).convert("RGB").save(target, quality=90)
            done[media_id] = files[stem].name.strip()
    for media_id, (stem, box) in CROP.items():
        if stem in files:
            Image.open(files[stem]).convert("RGB").crop(box).save(out / names[media_id], quality=90)
            done[media_id] = f"cut from {files[stem].name.strip()}"
    for m in MEDIA:
        path = out / m["file_name"]
        size = path.stat().st_size if path.exists() else 0
        status = "MISSING" if not size else ("TOO BIG" if size > WHATSAPP_IMAGE_LIMIT else "ok")
        print(f"{status:8} {m['id']:24} {m['file_name']:28} {size // 1024:5} KB  {done.get(m['id'], '')}")
    unused = sorted(set(files) - set(COPY))
    if unused:
        print("not used:", ", ".join(unused))


if __name__ == "__main__":
    main()
