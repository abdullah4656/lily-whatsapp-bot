"""Owner alerts (spec §9, §14.7): WhatsApp the owner about new alerts; after 15 minutes without
an owner action remind the owner and send the customer ONE polite "still checking" message
(blocking alerts only, inside the 24h window only)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.logging import log
from app.owner.notify import CustomerNotifier, OwnerNotifier, SettingsProvider
from app.owner.texts import STILL_CHECKING, lang
from app.repositories.conversations import ConversationStore


class AlertJobs:
    def __init__(
        self,
        store: ConversationStore,
        owner: OwnerNotifier,
        customers: CustomerNotifier,
        settings: SettingsProvider,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store = store
        self.owner = owner
        self.customers = customers
        self.settings = settings
        self.clock = clock

    async def run_once(self) -> dict[str, int]:
        now = self.clock()
        minutes = int((await self.settings()).get("owner_alert_reminder_minutes", 15))
        counts = {"notified": 0, "reminded": 0, "customers": 0}
        alerts = await self.store.list_alerts("open")
        notified_conversations: set = set()
        for a in sorted(alerts, key=lambda a: a.created_at):
            conv = await self.store.get(a.conversation_id)
            if a.owner_notified_at is None:
                sent = await self.owner.alert(a, conv)
                if sent or not self.owner.enabled:  # disabled: the Inbox is the only channel
                    await self.store.update_alert(a.id, owner_notified_at=now)
                    counts["notified"] += sent
            if now - a.created_at < timedelta(minutes=minutes) or a.owner_reminded_at:
                continue
            await self.owner.reminder(a, conv)
            await self.store.update_alert(a.id, owner_reminded_at=now)
            counts["reminded"] += 1
            if not a.blocking or a.customer_notified_at or conv is None:
                continue
            # one "still checking" per conversation, even with several open alerts
            already = (
                any(o.customer_notified_at for o in alerts if o.conversation_id == conv.id)
                or conv.id in notified_conversations
            )
            if not already and conv.mode == "waiting_owner":
                try:
                    if await self.customers.send(conv, STILL_CHECKING[lang(conv.language)],
                                                 inside_window_only=True):  # fmt: skip
                        counts["customers"] += 1
                except Exception as exc:  # noqa: BLE001
                    log.warning("still_checking_failed", error=str(exc))
            notified_conversations.add(conv.id)
            await self.store.update_alert(a.id, customer_notified_at=now)
        return counts
