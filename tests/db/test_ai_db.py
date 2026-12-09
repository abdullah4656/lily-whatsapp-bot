"""An AI turn on real Postgres: Postgres stores, the SQL hold functions, bot.tool_logs."""

import random
from datetime import UTC, date, datetime

from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.orchestrator import Orchestrator
from app.ai.tools import ToolDeps
from app.catalog import Catalog
from app.clients.shopify import FakeShopifyClient
from app.clients.whatsapp import FakeWhatsAppClient
from app.domain.enums import EscalationReason, HoldStatus, Slot, SlotStatus
from app.media.library import InMemoryMediaStore, MediaLibrary
from app.pricing.catalog import PriceBook
from app.pricing.delivery import DeliveryMatcher
from app.repositories.bot_holds import PostgresBotHoldStore
from app.repositories.conversations import PostgresConversationStore
from app.repositories.postgres_booking import PostgresBookingRepository
from app.repositories.tool_logs import PostgresToolLogStore, ToolLog
from app.seed.data import fake_shopify_prices
from app.whatsapp.sender import Sender
from tests.ai.conftest import ScriptedModel, text, tool


async def test_tool_logs_and_alerts(bot_engine):
    sessions = async_sessionmaker(bot_engine, expire_on_commit=False)
    store = PostgresConversationStore(sessions)
    logs = PostgresToolLogStore(sessions)
    conv = await store.get_or_create(f"+9656{random.randint(1000000, 9999999)}")
    await logs.add(ToolLog(conv.id, None, "get_delivery_fee", {"area": "x"}, {"fee": "3"}, 4))
    await logs.add(ToolLog(conv.id, None, "model", None, {"stop_reason": "end_turn"}, 900,
                           {"input_tokens": 100, "cache_read_input_tokens": 80}))  # fmt: skip
    assert await logs.outputs_for(conv.id) == [{"fee": "3"}]

    a1 = await store.create_alert(conv.id, EscalationReason.UNKNOWN_AREA, "مزرعة")
    a2 = await store.create_alert(conv.id, EscalationReason.BOOKING_READY_FOR_PAYMENT, "جاهز")
    alerts = await store.alerts_for(conv.id)
    assert [a.id for a in alerts] == [a2, a1]
    assert alerts[1].blocking and not alerts[0].blocking and alerts[0].status == "open"


async def test_ai_turn_holds_on_postgres(bot_engine, tmp_path):
    sessions = async_sessionmaker(bot_engine, expire_on_commit=False)
    store = PostgresConversationStore(sessions)
    tool_logs = PostgresToolLogStore(sessions)
    booking = PostgresBookingRepository(sessions)
    holds = PostgresBotHoldStore(sessions)
    catalog = Catalog.from_seed()
    catalog.settings["bot_mode"] = "auto"
    whatsapp = FakeWhatsAppClient()
    media = MediaLibrary(InMemoryMediaStore(), whatsapp, tmp_path)
    deps = ToolDeps(catalog, PriceBook(FakeShopifyClient(fake_shopify_prices()), catalog),
                    DeliveryMatcher(await booking.get_delivery_zones()), booking, holds, store,
                    media, tool_logs)  # fmt: skip

    async def provide():
        return deps

    # a far-away date nobody else uses in the DB tests
    day = date(2027, random.randint(1, 12), random.randint(1, 28))
    model = ScriptedModel([
        [tool("save_booking_details", {"fields": {"package": "stand_naseem",
                                                  "date": day.isoformat(), "slot": "morning"}}),
         tool("hold_slot")],
        [text("من عيوني حاضر إن شاء الله ✨ بس ما عليكم أمر ردوا علينا بالكثير خلال ساعة 🙏")],
    ])  # fmt: skip
    orch = Orchestrator(model, provide, store, Sender(whatsapp, store, media), tool_logs)

    conv = await store.get_or_create(f"+9656{random.randint(1000000, 9999999)}")
    await store.add_message(conv.id, "in", "text", text="انطروني شوي أمانة")
    await store.touch(conv.id, customer_at=datetime.now(UTC))
    out = await orch.handle_turn(conv.id)

    assert out.guard_problems == [] and len(whatsapp.sent) == 1
    conv = await store.get(conv.id)
    assert conv.active_hold_id is not None and conv.stage == "collecting"
    [h] = await holds.active_for_conversation(conv.id)
    assert h.hold_type.value == "soft"
    # The hold blocks the linked stand for everyone (website included)
    assert (
        await booking.slot_status("product-8811194319045", day, Slot.MORNING)
        is SlotStatus.LINKED_BOOKED
    )

    async with bot_engine.connect() as c:
        tools = (await c.execute(sql(
            "select tool from bot.tool_logs where conversation_id = :c order by id"),
            {"c": conv.id})).scalars().all()  # fmt: skip
    assert tools == ["model", "save_booking_details", "hold_slot", "model"]
    await booking.release_hold(h.hold_id, HoldStatus.RELEASED)
