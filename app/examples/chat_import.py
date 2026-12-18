"""Import WhatsApp chat exports ("Export chat → Without media") as Lily reply examples.

    uv run python -m app.examples.chat_import chats/*.txt --business "Lily Service" --dry-run
    uv run python -m app.examples.chat_import chats/*.txt --business "Lily Service"

Each export becomes pairs: what the customer wrote → what Lily answered next. Phone numbers,
e-mails, links and the customer's name are removed before anything is stored. --dry-run prints
what would be imported and stores nothing. The chat files themselves are client data: keep them
out of git (they are read, never copied into the project).
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.examples.store import Example

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_INVISIBLE = re.compile("[‎‏‪-‮⁦-⁩﻿]")
# iPhone: "[16/12/2026, 9:15:03 PM] Name: text"   Android: "16/12/2026, 21:15 - Name: text"
_HEADER = re.compile(
    r"^\[?(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4})[,،]?\s+(\d{1,2}:\d{2}(?::\d{2})?)"
    r"\s*(?:[APap]\.?[Mm]\.?|ص|م)?\]?\s*(?:-\s*)?([^:]{1,60}?):\s?(.*)$"
)
# a dated line without "Name:" is a WhatsApp system line ("… end-to-end encrypted", "… joined")
_DATED = re.compile(r"^\[?\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}[,،]?\s+\d{1,2}:\d{2}")
_SKIP = re.compile(
    r"omitted|<Media omitted>|end-to-end|مشفرة|تم حذف هذه الرسالة|This message was deleted|"
    r"الوسائط غير مدرجة|غير مدرجة|تم استبعاد|missed (?:voice|video) call|مكالمة|"
    r"^null$|^\s*$",
    re.I,
)
_PHONE = re.compile(r"\+?\d[\d\s\-]{6,}\d")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]*\w")
_URL = re.compile(r"(?:https?://|www\.)[^\s،]+")
MAX_REPLY_CHARS = 700  # longer "replies" are pasted policies/menus, not conversation


@dataclass
class Message:
    sender: str
    text: str


def _clean_line(line: str) -> str:
    return _INVISIBLE.sub("", line.translate(_DIGITS)).rstrip("\r")


def parse_export(content: str) -> list[Message]:
    messages: list[Message] = []
    for raw in content.splitlines():
        line = _clean_line(raw)
        m = _HEADER.match(line)
        if m:
            messages.append(Message(m.group(3).strip(), m.group(4)))
        elif _DATED.match(line):
            continue  # system line, never part of the previous message
        elif messages:
            messages[-1].text += "\n" + line  # a message written over several lines
    return [m for m in messages if not _SKIP.search(m.text.strip())]


def anonymise(text: str, names: list[str]) -> str:
    """Removes phone numbers, e-mails, links and the senders' names as WhatsApp shows them.
    Limitation: a name written in another script inside a message (sender "Noura", text "نورة")
    is not recognised; review a --dry-run before importing."""
    text = _URL.sub("[رابط]", _EMAIL.sub("[إيميل]", _PHONE.sub("[رقم]", text)))
    for name in names:
        for part in {name, *name.split()}:
            if len(part) > 2:
                text = text.replace(part, "[الاسم]")
    return text.strip()


def pairs(messages: list[Message], business: set[str]) -> list[tuple[str, str]]:
    """Customer block → the business block right after it (consecutive messages merged)."""
    blocks: list[Message] = []
    for m in messages:
        if blocks and blocks[-1].sender == m.sender:
            blocks[-1].text += "\n" + m.text
        else:
            blocks.append(Message(m.sender, m.text))
    customers = sorted({b.sender for b in blocks if b.sender not in business})
    out = []
    for prev, cur in zip(blocks, blocks[1:], strict=False):
        if prev.sender not in business and cur.sender in business:
            q, a = anonymise(prev.text, customers), anonymise(cur.text, customers)
            if len(q) >= 2 and 2 <= len(a) <= MAX_REPLY_CHARS:
                out.append((q, a))
    return out


def guess_business(exports: list[list[Message]]) -> str | None:
    """With several chats the business is the one sender present in (nearly) all of them."""
    if len(exports) < 2:
        return None
    seen = Counter(s for msgs in exports for s in {m.sender for m in msgs})
    name, count = seen.most_common(1)[0]
    return name if count >= max(2, int(len(exports) * 0.8)) else None


async def _store(examples: list[Example]) -> int:
    from app.config import get_settings
    from app.db import make_engine, make_session_factory
    from app.examples.index import ExampleIndex
    from app.examples.store import PostgresExampleStore
    from app.wiring import build_embedder

    settings = get_settings()
    embedder = build_embedder(settings)
    if embedder is None:
        raise SystemExit("no embedding key: set EMBEDDING_API_KEY or TRANSCRIPTION_API_KEY")
    engine = make_engine(settings)
    try:
        index = ExampleIndex(PostgresExampleStore(make_session_factory(engine)), embedder)
        return await index.add(examples)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument(
        "--business",
        action="append",
        default=[],
        help="Lily's name as it appears in the export (repeat for several)",
    )
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    exports = [parse_export(f.read_text(encoding="utf-8", errors="replace")) for f in a.files]
    business = set(a.business) or ({g} if (g := guess_business(exports)) else set())
    if not business:
        raise SystemExit('cannot tell which sender is Lily: pass --business "<name in export>"')
    found = [p for msgs in exports for p in pairs(msgs, business)]
    unique = list(dict.fromkeys(found))
    print(f"{len(a.files)} chats, business = {sorted(business)}, {len(unique)} example pairs",
          file=sys.stderr)  # fmt: skip
    for q, r in unique[:5]:
        print(f"\nCustomer: {q}\nLily: {r}", file=sys.stderr)
    if a.dry_run:
        return
    added = asyncio.run(_store([Example(q, r, "chat_export") for q, r in unique]))
    print(f"\nstored {added} new examples", file=sys.stderr)


if __name__ == "__main__":
    main()
