"""Owner side on top of the Phase 4 harness: same clock, stores, fakes and scripted model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pytest

from app.jobs.alerts import AlertJobs
from app.jobs.holds import ConversionHandler, HoldJobs
from app.owner.notify import CustomerNotifier, OwnerNotifier
from app.owner.service import OwnerService
from tests.ai.conftest import Harness, make_harness

OWNER = "+96599990000"


@dataclass
class OwnerSide:
    h: Harness
    customers: CustomerNotifier
    owner_notifier: OwnerNotifier
    conversion: ConversionHandler
    hold_jobs: HoldJobs
    alert_jobs: AlertJobs
    owner: OwnerService
    followups: list

    async def conv(self):
        return await self.h.conversation()

    def age_alerts(self, minutes: int) -> None:
        """Alerts are stamped with the real clock: move them relative to the harness clock."""
        for a in self.h.store.alerts:
            a["created_at"] = self.h.clock.now - timedelta(minutes=minutes)

    async def recent_customer_message(self) -> None:
        conv = await self.conv()
        await self.h.store.touch(conv.id, customer_at=self.h.clock.now)


def make_owner_side(tmp_path, bot_mode: str = "auto", owner_phone: str | None = OWNER) -> OwnerSide:
    h = make_harness(tmp_path, bot_mode=bot_mode)

    async def settings():
        return h.catalog.settings

    customers = CustomerNotifier(h.sender, settings)
    notifier = OwnerNotifier(h.whatsapp, owner_phone)
    conversion = ConversionHandler(h.orch.deps, h.store, customers, clock=h.clock)
    hold_jobs = HoldJobs(h.orch.deps, h.store, customers, conversion, clock=h.clock)
    h.deps.on_slot_contested = hold_jobs.nudge_holders
    alert_jobs = AlertJobs(h.store, notifier, customers, settings, clock=h.clock)
    followups: list = []

    async def followup(cid, update):
        followups.append((cid, update))
        return await h.orch.handle_turn(cid, owner_update=update)

    owner = OwnerService(h.store, h.sender, customers, h.orch.deps, h.tool_logs, followup,
                         clock=h.clock)  # fmt: skip
    return OwnerSide(h, customers, notifier, conversion, hold_jobs, alert_jobs, owner, followups)


@pytest.fixture
def o(tmp_path) -> OwnerSide:
    return make_owner_side(tmp_path)
