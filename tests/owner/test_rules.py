"""Temporary owner rules: switches enforced in code, notes in the turn context, owner API,
WhatsApp #commands. Everything goes back to normal when a rule is cancelled or expires."""

from datetime import date, timedelta

import pytest

from app.ai.tools import ToolExecutor
from app.domain.time import KUWAIT_TZ
from app.owner.commands import OwnerCommands
from app.owner.rules import ActiveRules, InMemoryRuleStore, RuleError, RuleKind, validate
from app.owner.service import OwnerError
from tests.ai.conftest import DAFWA_FIELDS, NOW, text, tool
from tests.owner.conftest import make_owner_side

K = RuleKind


@pytest.fixture
def o(tmp_path):
    side = make_owner_side(tmp_path)
    side.h.deps.rules = InMemoryRuleStore()
    return side


async def active(o) -> ActiveRules:
    return ActiveRules.from_rules(await o.h.deps.rules.active(o.h.clock()), o.h.clock())


async def state_with_rules(o):
    state = await o.h.state()
    state.rules = await active(o)
    return state


# ---- the rules themselves -----------------------------------------------------------------
def test_validate():
    pk = {"ice_cream", "lily_cake"}
    assert validate("pause_deema", {"x": 1}, pk) == {}
    assert validate("pause_package", {"package": "ice_cream"}, pk) == {"package": "ice_cream"}
    assert validate("close_dates", {"from": "2026-12-25"}, pk) == {
        "from": "2026-12-25",
        "to": "2026-12-25",
    }
    assert validate("note", {"text": "  delay   in Jahra "}, pk) == {"text": "delay in Jahra"}
    for kind, value in [("pause_package", {"package": "x"}), ("close_dates", {"from": "25/12"}),
                        ("close_dates", {"from": "2026-12-25", "to": "2026-12-24"}),
                        ("note", {"text": " "}), ("note", {"text": "x" * 501}), ("nope", {})]:  # fmt: skip
        with pytest.raises(RuleError):
            validate(kind, value, pk)


async def test_active_ended_and_cancelled_rules():
    store, now = InMemoryRuleStore(), NOW
    await store.add(K.PAUSE_DEEMA, {}, "w", None)
    await store.add(K.NOTE, {"text": "old"}, "w", now - timedelta(minutes=1))  # expired
    gone = await store.add(K.PAUSE_BOT, {}, "w", None)
    await store.cancel(gone.id, "w", now)
    await store.add(K.CLOSE_DATES, {"from": "2026-12-25", "to": "2026-12-27"}, "w", None)
    r = ActiveRules.from_rules(await store.active(now), now)
    assert r.deema_paused and not r.bot_paused and not r.notes
    assert r.date_closed(date(2026, 12, 26)) and not r.date_closed(date(2026, 12, 28))
    assert await store.cancel(gone.id, "w", now) is None  # already ended


def test_context_block():
    r = ActiveRules(deema_paused=True, paused_packages=frozenset({"ice_cream"}),
                    closed=((date(2026, 12, 25), date(2026, 12, 25)),),
                    notes=(("Jahra deliveries late today", None),))  # fmt: skip
    block = r.context({"ice_cream": "ضيافة الآيس كريم"}, KUWAIT_TZ)
    assert block.startswith("<temporary_owner_rules>") and "never override hard_rules" in block
    for part in [
        "Deema is temporarily unavailable",
        "ضيافة الآيس كريم",
        "Jahra deliveries late today",
    ]:
        assert part in block
    assert "2026-12-25" not in block  # closed dates only through check_availability
    assert ActiveRules().context({}, KUWAIT_TZ) is None
    only_closed = ActiveRules(closed=((date(2026, 12, 25), date(2026, 12, 25)),))
    assert only_closed.context({}, KUWAIT_TZ) is None


# ---- switches are enforced by the tools ---------------------------------------------------------
async def test_paused_package_is_unavailable_everywhere(o):
    await o.h.deps.rules.add(K.PAUSE_PACKAGE, {"package": "stand_dafwa"}, "w", None)
    ex, state = ToolExecutor(o.h.deps), await state_with_rules(o)
    out, _ = await ex.execute(state, "check_availability",
                              {"package": "stand_dafwa", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "unavailable" and "temporarily" in out["note"]
    info, _ = await ex.execute(state, "get_package_info", {"package": "stand_dafwa"})
    assert info["temporarily_unavailable"] is True
    other, _ = await ex.execute(state, "check_availability",
                                {"package": "lily_cake", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert other["status"] == "available"
    assert "stand_dafwa" not in [a["package"] for a in other["alternatives"]]
    await ex.execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    assert (await ex.execute(state, "hold_slot", {}))[0]["status"] == "unavailable"
    await ex.execute(state, "build_quote", {})
    out, _ = await ex.execute(state, "submit_for_payment", {"payment_method": "link"})
    assert out["status"] == "unavailable" and o.h.booking.holds == {}


async def test_closed_dates(o):
    await o.h.deps.rules.add(K.CLOSE_DATES, {"from": "2026-12-20", "to": "2026-12-21"}, "w", None)
    ex, state = ToolExecutor(o.h.deps), await state_with_rules(o)
    out, _ = await ex.execute(state, "check_availability",
                              {"package": "lily_cake", "date": "2026-12-21", "slot": "morning"})  # fmt: skip
    assert out["status"] == "unavailable" and out["alternatives"] == []
    assert "no package can be booked on this date" in out["note"]
    assert out["other_slot_free_for_this_package"] is False
    ok, _ = await ex.execute(state, "check_availability",
                             {"package": "lily_cake", "date": "2026-12-22", "slot": "morning"})  # fmt: skip
    assert ok["status"] == "available"


async def test_deema_paused_link_still_works(o):
    await o.h.deps.rules.add(K.PAUSE_DEEMA, {}, "w", None)
    ex, state = ToolExecutor(o.h.deps), await state_with_rules(o)
    await ex.execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    await ex.execute(state, "build_quote", {})
    out, _ = await ex.execute(state, "submit_for_payment", {"payment_method": "deema"})
    assert out["status"] == "deema_unavailable" and o.h.booking.holds == {}
    out, _ = await ex.execute(state, "submit_for_payment", {"payment_method": "link"})
    assert out["status"] == "submitted"


async def test_back_to_normal_after_cancel(o):
    rule = await o.h.deps.rules.add(K.PAUSE_PACKAGE, {"package": "stand_dafwa"}, "w", None)
    await o.h.deps.rules.cancel(rule.id, "w", o.h.clock())
    ex, state = ToolExecutor(o.h.deps), await state_with_rules(o)
    out, _ = await ex.execute(state, "check_availability",
                              {"package": "stand_dafwa", "date": "2026-12-20", "slot": "evening"})  # fmt: skip
    assert out["status"] == "available"


# ---- the orchestrator -----------------------------------------------------------------------
async def test_bot_paused_means_no_reply(o):
    await o.h.deps.rules.add(K.PAUSE_BOT, {}, "w", None)
    assert await o.h.customer("السلام عليكم") is None
    assert o.h.model.requests == [] and o.h.sent() == []
    [rule] = await o.h.deps.rules.active(o.h.clock())
    await o.h.deps.rules.cancel(rule.id, "w", o.h.clock())
    o.h.model.add([text("هلا والله 💜")])
    out = await o.h.customer("موجودين؟")
    assert out.text == "هلا والله 💜"


async def test_notes_and_switches_reach_the_model(o):
    rules = o.h.deps.rules
    await rules.add(
        K.NOTE, {"text": "توصيل الجهراء متأخر ساعة اليوم"}, "w", NOW + timedelta(hours=3)
    )
    await rules.add(K.PAUSE_DEEMA, {}, "w", None)
    await rules.add(K.NOTE, {"text": "expired"}, "w", NOW - timedelta(minutes=5))
    o.h.model.add([text("أهلاً 💜")])
    await o.h.customer("السلام عليكم")
    context = o.h.model.requests[0]["messages"][-1]
    assert context["role"] == "system"
    assert "توصيل الجهراء متأخر ساعة اليوم" in context["content"]
    assert "(until 2026-12-04 13:00)" in context["content"]
    assert "Deema is temporarily unavailable" in context["content"]
    assert "expired" not in context["content"]
    assert "<temporary_rules>" in o.h.model.requests[0]["system"][0]["text"]


async def test_no_rules_no_block(o):
    o.h.model.add([text("أهلاً 💜")])
    await o.h.customer("السلام عليكم")
    assert "temporary_owner_rules" not in o.h.model.requests[0]["messages"][-1]["content"]


async def test_switch_tool_output_after_model_call(o):
    """The model tries Deema while it is paused: the tool refuses, the model offers the link."""
    await o.h.deps.rules.add(K.PAUSE_DEEMA, {}, "w", None)
    state = await o.h.state()
    await ToolExecutor(o.h.deps).execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    o.h.model.add([tool("build_quote")], [tool("submit_for_payment", {"payment_method": "deema"})],
                  [text("ديمه مو متوفرة حالياً، نرسل لكم رابط الدفع؟ 💜")])  # fmt: skip
    out = await o.h.customer("أبي أدفع بديمه")
    assert "deema_unavailable" in str(o.h.model.requests[-1]["messages"][-1])
    assert out.text.startswith("ديمه مو متوفرة") and o.h.booking.holds == {}


# ---- owner service ---------------------------------------------------------------------------
async def test_owner_service_rules(o):
    s = o.owner
    a = await s.add_rule("pause_deema", None, None, "wafaa")
    again = await s.add_rule("pause_deema", None, None, "wafaa")
    assert again["already_active"] and again["id"] == a["id"]
    await s.add_rule("pause_package", {"package": "ice_cream"}, None, "wafaa")
    note = await s.add_rule("note", {"text": "x"}, NOW + timedelta(hours=1), "wafaa")
    view = await s.rules()
    assert [r["kind"] for r in view["active"]] == ["pause_deema", "pause_package", "note"]
    assert view["active"][1]["label"] == "Package paused: ضيافة الآيس كريم"
    await s.cancel_rule(note["id"], "wafaa")
    view = await s.rules()
    assert len(view["active"]) == 2 and view["recent"][0]["cancelled_by"] == "wafaa"
    with pytest.raises(OwnerError) as e:
        await s.cancel_rule(note["id"], "wafaa")
    assert e.value.status == 404
    for kind, value, ends in [("pause_package", {"package": "nope"}, None),
                              ("note", {"text": "x"}, NOW - timedelta(minutes=1)),
                              ("note", {"text": "x"}, NOW.replace(tzinfo=None))]:  # fmt: skip
        with pytest.raises(OwnerError) as e:
            await s.add_rule(kind, value, ends, "wafaa")
        assert e.value.status == 422


# ---- WhatsApp #commands ------------------------------------------------------------------------
async def test_whatsapp_commands(o):
    c = OwnerCommands(o.owner)
    assert "#pause deema" in await c.handle("#help")
    assert "ما في قواعد" in await c.handle("#rules")
    assert "Deema paused" in await c.handle("#pause deema")
    assert "مفعل من قبل" in await c.handle("#ايقاف ديمه")
    assert "ضيافة الآيس كريم" in await c.handle("#pause ice cream")
    assert "ليلي كيك" in await c.handle("#pause ليلي كيك")
    assert "ما عرفت" in await c.handle("#pause something odd")
    assert "Closed: 2026-12-25 → 2026-12-27" in await c.handle("#close 25/12 27/12")
    assert "لين 04/12 12:00" in await c.handle("#note 2h توصيل الجهراء متأخر")
    assert "(لين تلغونها)" in await c.handle("#note المكيف خربان بالمخزن")
    listing = await c.handle("#rules")
    assert listing.count("\n") == 6 and "1. Deema paused" in listing
    r = await active(o)
    assert r.deema_paused and r.paused_packages == {"ice_cream", "lily_cake"}
    assert r.notes[0] == ("توصيل الجهراء متأخر", NOW + timedelta(hours=2))
    assert "رجع طبيعي" in await c.handle("#resume deema")
    assert "رجع طبيعي" in await c.handle("#open 26/12")
    assert "تم إلغاء" in await c.handle("#cancel 1")  # now the ice cream pause
    r = await active(o)
    assert not r.deema_paused and not r.closed and r.paused_packages == {"lily_cake"}
    assert "رقم القاعدة" in await c.handle("#cancel 9")


async def test_owner_command_through_whatsapp(tmp_path):
    from app.clients.factory import build_clients
    from app.config import Settings
    from app.media.library import InMemoryMediaStore
    from app.repositories.conversations import InMemoryConversationStore
    from app.whatsapp.payloads import parse_webhook
    from app.wiring import build_services
    from tests.whatsapp.conftest import load

    s = Settings(_env_file=None, app_env="test", use_fake_clients=True, turn_handler="none",
                 media_dir=tmp_path, run_jobs=False, owner_whatsapp_number="96550000000")  # fmt: skip
    clients = build_clients(s, None)
    services = build_services(s, clients, None, conversations=InMemoryConversationStore(),
                              media_store=InMemoryMediaStore(), debounce_seconds=0.01)  # fmt: skip
    payload = load("text")
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["text"]["body"] = "#pause deema"
    await services.ingest.handle_batch(parse_webhook(payload))
    [reply] = clients.whatsapp.sent
    assert reply.to.lstrip("+") == "96550000000" and "Deema paused" in reply.payload["text"]
    rules = await (await services.parts.deps()).rules.active(services.owner.clock())
    assert [r.kind for r in rules] == ["pause_deema"]


async def test_bill_has_no_deema_line_while_deema_is_paused(o):
    ex, state = ToolExecutor(o.h.deps), await o.h.state()
    await ex.execute(state, "save_booking_details", {"fields": DAFWA_FIELDS})
    normal, _ = await ex.execute(state, "build_quote", {})
    assert normal["text"].endswith("مع ديمه الحساب: 10.25 دك")
    await o.h.deps.rules.add(K.PAUSE_DEEMA, {}, "w", None)
    state = await state_with_rules(o)
    paused, _ = await ex.execute(state, "build_quote", {})
    assert paused["text"].endswith("الإجمالي: 41 دك") and "deema" not in paused
