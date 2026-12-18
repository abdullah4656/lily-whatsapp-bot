"""Lily's real replies as style examples (RAG): import, search, use, learn."""

import pytest

from app.examples.chat_import import anonymise, guess_business, pairs, parse_export
from app.examples.index import ExampleIndex, examples_context
from app.examples.store import Example, FakeEmbedder, InMemoryExampleStore

IPHONE = """\
[16/12/2026, 9:15:03 PM] Lily Service: ‎Messages and calls are end-to-end encrypted.
[16/12/2026, 9:15:10 PM] نورة أحمد: السلام عليكم
[16/12/2026, 9:15:12 PM] نورة أحمد: بكم ضيافة موج؟
[16/12/2026, 9:16:00 PM] Lily Service: وعليكم السلام 💜
ضيافة موج 60 دك
[16/12/2026, 9:17:00 PM] نورة أحمد: ‎image omitted
[16/12/2026, 9:18:00 PM] نورة أحمد: رقمي 99887766 ونورة تستلم
[16/12/2026, 9:18:30 PM] Lily Service: أبشري 💜
"""
ANDROID = """\
١٦‏/١٢‏/٢٠٢٦، ٩:١٥ م - Lily Service: هلا والله
16/12/2026, 21:20 - Sara: عندكم ستاند قهوة؟
16/12/2026, 21:21 - Lily Service: إي عندنا ستاند دفوة 💜
16/12/2026, 21:22 - Sara joined using this group's invite link
"""


def test_iphone_export_is_parsed():
    msgs = parse_export(IPHONE)
    assert [m.sender for m in msgs] == ["نورة أحمد", "نورة أحمد", "Lily Service",
                                        "نورة أحمد", "Lily Service"]  # fmt: skip
    assert msgs[2].text == "وعليكم السلام 💜\nضيافة موج 60 دك"  # a reply over two lines


def test_android_export_with_arabic_digits_and_system_lines():
    msgs = parse_export(ANDROID)
    assert [(m.sender, m.text) for m in msgs] == [
        ("Lily Service", "هلا والله"), ("Sara", "عندكم ستاند قهوة؟"),
        ("Lily Service", "إي عندنا ستاند دفوة 💜"),
    ]  # fmt: skip


def test_pairs_merge_bubbles_and_remove_personal_data():
    found = pairs(parse_export(IPHONE), {"Lily Service"})
    assert found == [
        ("السلام عليكم\nبكم ضيافة موج؟", "وعليكم السلام 💜\nضيافة موج 60 دك"),
        ("رقمي [رقم] و[الاسم] تستلم", "أبشري 💜"),
    ]


def test_anonymise():
    text = "كلموني 99887766 أو +965 5555 4444، sara@x.com، https://maps.app/x يا سارة"
    assert anonymise(text, ["سارة"]) == "كلموني [رقم] أو [رقم]، [إيميل]، [رابط] يا [الاسم]"


def test_business_is_guessed_only_with_several_chats():
    one = parse_export(ANDROID)
    assert guess_business([one]) is None
    assert guess_business([one, parse_export(IPHONE)]) == "Lily Service"


# ---- search -------------------------------------------------------------------------------
async def _index(*pairs_):
    index = ExampleIndex(InMemoryExampleStore(), FakeEmbedder())
    await index.add([Example(q, a, "chat_export") for q, a in pairs_])
    return index


async def test_the_most_similar_past_replies_are_found():
    index = await _index(("بكم ضيافة موج", "ضيافة موج 60 دك 💜"),
                         ("وين مكان العبارة", "تحت الستاند 💜"),
                         ("بكم ضيافة الورد", "ضيافة الورد 47 دك 💜"))  # fmt: skip
    found = await index.similar(["بكم ضيافة موج؟ لو سمحتي"])
    assert found[0].reply_text == "ضيافة موج 60 دك 💜"
    assert "تحت الستاند 💜" not in [e.reply_text for e in found]  # unrelated: not shown


async def test_no_embedder_or_no_examples_means_no_examples():
    assert await ExampleIndex(InMemoryExampleStore(), None).similar(["بكم"]) == []
    assert await ExampleIndex(InMemoryExampleStore(), FakeEmbedder()).similar(["بكم"]) == []


async def test_a_failing_embedder_never_breaks_the_reply():
    class Broken(FakeEmbedder):
        async def embed(self, texts):
            raise RuntimeError("down")

    index = await _index(("بكم", "60 دك"))
    index.embedder = Broken()
    assert await index.similar(["بكم"]) == []


async def test_duplicates_are_stored_once():
    index = await _index(("بكم", "60 دك"))
    assert await index.add([Example("بكم", "60 دك", "chat_export")]) == 0


def test_the_model_is_told_to_copy_style_not_facts():
    block = examples_context([Example("بكم موج", "60 دك 💜", "chat_export")])
    assert "Customer: بكم موج\nLily: 60 دك 💜" in block
    assert "Do NOT copy facts, prices or dates" in block
    assert examples_context([]) == ""


# ---- used in a turn, learned from the owner's edits ----------------------------------------
async def test_examples_reach_the_model(tmp_path):
    from tests.ai.conftest import make_harness, text

    h = make_harness(tmp_path)
    h.orch.examples = await _index(("بكم ضيافة موج", "ضيافة موج 60 دك 💜"))
    h.model.add([text("ضيافة موج 60 دك 💜")])
    out = await h.customer("بكم ضيافة موج؟")
    assert out.examples_used == 1
    context = h.model.requests[0]["messages"][-1]["content"]
    assert "<how_lily_answered_similar_messages>" in context and "ضيافة موج 60 دك 💜" in context


@pytest.mark.parametrize(("final", "learned"), [("هلا والله، تفضلوا 💜", True), ("هلا 💜", False)])
async def test_an_edited_draft_becomes_an_example(tmp_path, final, learned):
    from tests.ai.conftest import text
    from tests.owner.conftest import make_owner_side

    o = make_owner_side(tmp_path, bot_mode="draft")
    o.owner.examples = ExampleIndex(InMemoryExampleStore(), FakeEmbedder())
    o.h.model.add([text("هلا 💜")])
    await o.h.customer("السلام عليكم")
    [draft] = await o.owner.drafts()
    await o.owner.approve_draft(draft["id"], text=final)
    stored = await o.owner.examples.store.all()
    if learned:
        assert [(e.customer_text, e.reply_text, e.source) for e in stored] == [
            ("السلام عليكم", "هلا والله، تفضلوا 💜", "owner_edit")
        ]
    else:
        assert stored == []  # approved unchanged: nothing new to learn
