"""Local chat with the real model and everything else faked (spec §14.13 Phase 4).

    uv run python -m app.cli chat            # replies are shown as they would be sent
    uv run python -m app.cli chat --draft    # replies are stored as drafts (bot_mode = draft)

Needs ANTHROPIC_API_KEY in .env. Booking data, Shopify prices and WhatsApp are in-memory fakes
(seed catalog, sample delivery zones), so nothing real is booked or sent.
Commands:
  /state            mode, stage, draft, alerts
  /approve [note]   the owner approves every open alert (the bot then tells the customer)
  /reject [note]    the owner declines every open alert
  /reset  /quit
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime

from app.ai.orchestrator import AnthropicModel, Orchestrator
from app.ai.tools import ToolDeps
from app.catalog import Catalog
from app.clients.shopify import FakeShopifyClient
from app.clients.whatsapp import FakeWhatsAppClient
from app.config import get_settings
from app.logging import configure_logging
from app.media.library import InMemoryMediaStore, MediaLibrary
from app.owner.notify import CustomerNotifier
from app.owner.service import OwnerError, OwnerService
from app.pricing.catalog import PriceBook
from app.pricing.delivery import DeliveryMatcher
from app.repositories.bot_holds import InMemoryBotHoldStore
from app.repositories.conversations import InMemoryConversationStore
from app.repositories.fake_booking import FakeBookingRepository
from app.repositories.tool_logs import InMemoryToolLogStore
from app.seed.data import fake_shopify_prices
from app.whatsapp.sender import Sender


class CliMedia(MediaLibrary):
    """Every image counts as available; nothing is uploaded."""

    async def available(self, media_id: str) -> bool:
        return await self.store.get(media_id) is not None

    async def wa_media_id(self, media_id: str) -> str:
        await self.item(media_id)
        return f"cli-{media_id}"


async def chat(phone: str, draft: bool, show_tools: bool) -> None:
    settings = get_settings()
    configure_logging("WARNING")
    if not settings.anthropic_api_key:
        sys.exit("ANTHROPIC_API_KEY is not set (.env). See README → Phase 4.")

    catalog = Catalog.from_seed()
    catalog.settings["bot_mode"] = "draft" if draft else "auto"
    store = InMemoryConversationStore()
    whatsapp = FakeWhatsAppClient()
    booking = FakeBookingRepository()
    tool_logs = InMemoryToolLogStore()
    media = CliMedia(InMemoryMediaStore(), whatsapp, settings.media_dir)
    sender = Sender(whatsapp, store, media)
    deps = ToolDeps(
        catalog, PriceBook(FakeShopifyClient(fake_shopify_prices()), catalog),
        DeliveryMatcher(booking.zones), booking, InMemoryBotHoldStore(), store, media, tool_logs,
    )  # fmt: skip

    async def provide() -> ToolDeps:
        return deps

    model = AnthropicModel(settings.anthropic_api_key.get_secret_value())
    orch = Orchestrator(model, provide, store, sender, tool_logs)
    pending: list = []  # owner follow-up turns, run in the foreground here

    async def settings_now() -> dict:
        return catalog.settings

    owner = OwnerService(store, sender, CustomerNotifier(sender, settings_now), provide, tool_logs,
                         followup=lambda cid, u: orch.handle_turn(cid, owner_update=u),
                         spawn=pending.append)  # fmt: skip
    conv = await store.get_or_create(phone, None)
    print(f"lily-bot local chat — {catalog.settings['model_main']}, "
          f"{'draft' if draft else 'auto'} mode. /quit to leave.\n")  # fmt: skip
    seen_logs = 0
    resets = 0
    try:
        while True:
            try:
                line = (await asyncio.to_thread(input, "you › ")).strip()
            except EOFError:
                break
            if not line:
                continue
            if line == "/quit":
                break
            if line == "/reset":
                resets += 1
                conv = await store.get_or_create(f"{phone}{resets}", None)  # a new customer
                print("(new conversation)\n")
                continue
            if line == "/state":
                c = await store.get(conv.id)
                print(json.dumps({"mode": c.mode, "stage": c.stage, "language": c.language,
                                  "draft": c.booking_draft,
                                  "alerts": [(a["reason"], a["status"]) for a in store.alerts]},
                                 ensure_ascii=False, indent=2, default=str))  # fmt: skip
                continue
            if line.split(" ", 1)[0] in ("/approve", "/reject"):
                verb, _, note = line.partition(" ")
                open_alerts = [a for a in store.alerts if a["status"] == "open"]
                if not open_alerts:
                    print("(no open alerts)\n")
                    continue
                before = len(whatsapp.sent)
                for a in open_alerts:
                    action = owner.approve if verb == "/approve" else owner.reject
                    try:
                        r = await action(a["id"], note or None, "cli")
                        print(
                            f"(owner {verb[1:]}d {a['reason']}: {json.dumps(r, ensure_ascii=False, default=str)})"
                        )
                    except OwnerError as exc:
                        print(f"(could not {verb[1:]} {a['reason']}: {exc.message})")
                while pending:
                    outcome = await pending.pop(0)
                    seen_logs = show(outcome, whatsapp, tool_logs, seen_logs, before, show_tools)
                    before = len(whatsapp.sent)
                continue

            now = datetime.now(UTC)
            await store.add_message(conv.id, "in", "text", text=line, created_at=now)
            await store.touch(conv.id, customer_at=now)
            before = len(whatsapp.sent)
            outcome = await orch.handle_turn(conv.id)
            seen_logs = show(outcome, whatsapp, tool_logs, seen_logs, before, show_tools)
    finally:
        await model.aclose()


def show(outcome, whatsapp, tool_logs, seen_logs: int, before: int, show_tools: bool) -> int:
    if show_tools:
        for e in tool_logs.entries[seen_logs:]:
            if e.tool != "model":
                print(f"   · {e.tool} {json.dumps(e.input, ensure_ascii=False)} → "
                      f"{json.dumps(e.output, ensure_ascii=False)[:300]}")  # fmt: skip
    seen_logs = len(tool_logs.entries)
    if outcome is None and len(whatsapp.sent) == before:
        print("(no reply: mode human or nothing new)\n")
        return seen_logs
    if outcome is not None and outcome.drafted:
        print(f"lily (draft) › {outcome.text}")
        for m in outcome.media:
            print(f"lily (draft) › [image {m}]")
    for s in whatsapp.sent[before:]:
        if s.kind == "text":
            print(f"lily › {s.payload['text']}")
        elif s.kind == "image":
            print(f"lily › [image {s.payload['media_id'].removeprefix('cli-')}]")
        elif s.kind == "template":
            print(f"lily → {s.to} [template {s.payload['name']}: {s.payload['params']}]")
    if outcome is None:
        print()
        return seen_logs
    for problems in outcome.guard_problems:
        print(f"   ! guard: {problems}")
    if outcome.escalations:
        print(f"   ! with the owner: {', '.join(outcome.escalations)}")
    if outcome.error:
        print(f"   ! error: {outcome.error}")
    print()
    return seen_logs


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("chat", help="chat with the bot locally (real model, fake data)")
    c.add_argument("--phone", default="+96550000000")
    c.add_argument("--draft", action="store_true", help="store replies as drafts")
    c.add_argument("--quiet", action="store_true", help="hide tool calls")
    args = parser.parse_args()
    if args.command == "chat":
        asyncio.run(chat(args.phone, args.draft, not args.quiet))


if __name__ == "__main__":
    main()
