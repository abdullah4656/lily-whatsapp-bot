"""Reply editor: may only cut sentences, never add or rewrite (app/ai/editor.py)."""

import asyncio

import pytest

from app.ai.editor import edit_reply, needs_check, split_parts
from app.ai.orchestrator import ModelConfig, ModelReply

CONFIG = ModelConfig(model="claude-haiku-5-5")
LONG = (
    "للأسف لا، كل صينية تكون من محل واحد 💜\n"
    "وإذا حبيتوا تجمعون المحلين تقدرون تضيفون صينية ثانية بضيافة موج. "
    "وإذا تحتاجون أي شي ثاني أنا حاضرة ✨"
)


class Editor:
    def __init__(self, answer: str = "", fail: Exception | None = None, delay: float = 0):
        self.answer, self.fail, self.delay, self.prompts = answer, fail, delay, []

    async def create(self, config, system, messages, tools, tool_choice=None):
        self.prompts.append(messages[0]["content"])
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return ModelReply([{"type": "text", "text": self.answer}], "end_turn")


@pytest.mark.parametrize("text", [LONG, "a\n\nb. c؟ d\n", "سطر واحد", "x.\ny! z"])
def test_split_parts_gives_the_text_back(text):
    assert "".join(p + s for p, s in split_parts(text)) == text


async def test_extra_sentences_are_cut():
    ed = Editor('{"keep": [1]}')
    r = await edit_reply(ed, CONFIG, LONG, ["يصير نص نوبلز ونص لامير؟"], [])
    assert r.text == "للأسف لا، كل صينية تكون من محل واحد 💜"
    assert len(r.removed) == 2
    assert "1. للأسف لا" in ed.prompts[0] and "يصير نص نوبلز" in ed.prompts[0]


async def test_text_from_a_tool_is_never_cut():
    phrase = "أبشروا، سجلنا الوقت اللي تفضلونه 🙏"
    text = f"{phrase}\nوبالمناسبة عندنا ستاند دفوة بعد للمشروبات الحارة لو تحبون تضيفونه للحفلة."
    r = await edit_reply(Editor('{"keep": [2]}'), CONFIG, text * 1, ["الساعة 4"],
                         [{"approved_phrase": phrase}])  # fmt: skip
    assert phrase in r.text


@pytest.mark.parametrize(
    "editor",
    [Editor("not json"), Editor('{"keep": []}'), Editor(fail=RuntimeError("down")),
     Editor('{"keep": [1]}', delay=10)],
)  # fmt: skip
async def test_any_problem_keeps_the_original(editor, monkeypatch):
    monkeypatch.setattr("app.ai.editor.TIMEOUT_SECONDS", 0.05)
    r = await edit_reply(editor, CONFIG, LONG, ["?"], [])
    assert r.text == LONG and not r.removed


def test_short_replies_and_fixed_texts_are_not_checked():
    assert not needs_check("ضيافة موج 60 دك 💜")
    assert not needs_check("ستاند دفوة 38 دك\nتوصيل السالمية 3 دك\n\nالإجمالي: 41 دك\n" * 3)
    assert not needs_check("لاعتماد الطلب يرجى تعبئة البيانات التالية:\n" + "الساعة:\n" * 20)
    assert needs_check(LONG)


async def test_keep_everything_returns_the_reply_unchanged():
    r = await edit_reply(Editor('{"keep": [1, 2, 3]}'), CONFIG, LONG, ["?"], [])
    assert r.text == LONG and r.checked and not r.removed
