"""Reply editor (client feedback 2026-12-16: "answer that thing, then wait").

A fast second model reads a reply and the customer's message and says which sentences to KEEP.
It can only cut: it never rewrites or adds, so it cannot invent a price, a fact or a promise.
Sentences that come from a tool (the bill, approved phrases, the booking form…) are always
kept. Short replies are not checked at all, and any problem keeps the original reply.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.logging import log

MIN_WORDS = 14  # shorter replies are already short: no check, no delay
TIMEOUT_SECONDS = 4.0
# Never edited: the bill, the booking form and other fixed texts
FIXED_MARKERS = ("الإجمالي:", "لاعتماد الطلب")

EDITOR_SYSTEM = """You check a WhatsApp reply written by a Lily Service customer-service employee in Kuwait before it is sent.
The owner's rule: the customer asks one thing → answer exactly that thing → stop. Short, natural, nothing extra.

You get the customer's latest message(s) and the reply split into numbered parts.
Keep a part when it:
- answers what the customer asked or said, or
- is the one next question the conversation needs (e.g. "فترة صباحية أو مسائية؟", "حابين تحجزون؟", "تأكدون الطلب؟"), or
- is a greeting answering the customer's greeting.
Remove a part when it:
- adds information, options, limits, policies, alternatives or prices the customer did not ask about,
- offers more help ("وإذا تحتاجون…", "أنا حاضرة"), repeats something, or explains too much,
- describes what the employee is doing ("أرسلت لكم…", "سجلت…"),
- talks about the customer or the picture instead of to the customer ("فسألتهم…", "الصورة ضيافة الورد…", "the customer wants…").
When in doubt, keep it. Never remove every part.
Answer with JSON only: {"keep": [part numbers]}"""


class LightModel(Protocol):
    async def create(self, config, system, messages, tools, tool_choice=None) -> Any: ...


@dataclass
class EditResult:
    text: str
    removed: list[str] = field(default_factory=list)
    checked: bool = False
    error: str | None = None


_SENTENCE_END = re.compile(r"(?<=[.!؟?])\s+")


def split_parts(text: str) -> list[tuple[str, str]]:
    """(part, separator after it) pairs; joining them gives the text back exactly."""
    parts: list[tuple[str, str]] = []
    for line, line_sep in re.findall(r"([^\n]*)(\n*)", text):
        if not line and not line_sep:
            continue
        pieces = _SENTENCE_END.split(line)
        seps = _SENTENCE_END.findall(line)
        for i, piece in enumerate(pieces):
            sep = seps[i] if i < len(seps) else line_sep
            parts.append((piece, sep))
    return parts


def _protected(part: str, tool_texts: list[str]) -> bool:
    p = part.strip()
    return bool(p) and any(p in t for t in tool_texts)


def tool_texts(outputs: list[Any]) -> list[str]:
    """Every string a tool returned this turn (approved phrases, the bill, the form…)."""
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str) and len(v) > 3:
            found.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(outputs)
    return found


def needs_check(text: str) -> bool:
    if len(text.split()) < MIN_WORDS or any(m in text for m in FIXED_MARKERS):
        return False
    return sum(1 for p, _ in split_parts(text) if p.strip()) > 1


async def edit_reply(
    model: LightModel, config: Any, text: str, customer_said: list[str], outputs: list[Any]
) -> EditResult:
    if not needs_check(text):
        return EditResult(text)
    parts = split_parts(text)
    numbered = [(i, p) for i, (p, _) in enumerate(parts, 1) if p.strip()]
    prompt = (
        "Customer:\n" + "\n".join(customer_said[-4:] or ["(no new text)"])
        + "\n\nReply parts:\n" + "\n".join(f"{i}. {p.strip()}" for i, p in numbered)
    )  # fmt: skip
    try:
        reply = await asyncio.wait_for(
            model.create(config, EDITOR_SYSTEM, [{"role": "user", "content": prompt}], []),
            TIMEOUT_SECONDS,
        )
        keep = set(_parse_keep(reply.text))
    except Exception as exc:  # noqa: BLE001 - the original reply is always a safe fallback
        log.warning("reply_editor_failed", error=str(exc))
        return EditResult(text, error=str(exc))

    texts = tool_texts(outputs)
    kept, removed = [], []
    for i, (part, sep) in enumerate(parts, 1):
        if not part.strip() or i in keep or _protected(part, texts):
            kept.append((part, sep))
        else:
            removed.append(part.strip())
    edited = "".join(p + s for p, s in kept).strip()
    edited = re.sub(r"\n{3,}", "\n\n", edited)
    if not edited or not removed:
        return EditResult(text, checked=True)
    return EditResult(edited, removed=removed, checked=True)


def _parse_keep(raw: str) -> list[int]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError(f"no JSON in editor reply: {raw!r}")
    keep = json.loads(m.group(0)).get("keep")
    if not isinstance(keep, list) or not keep or not all(isinstance(k, int) for k in keep):
        raise ValueError(f"bad keep list: {keep!r}")
    return keep
