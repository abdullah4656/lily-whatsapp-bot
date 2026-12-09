"""The /owner HTTP API: internal key, routes, error codes (app wiring with in-memory stores)."""

import pytest
from fastapi.testclient import TestClient

from app.clients.factory import build_clients
from app.config import Settings
from app.domain.enums import EscalationReason
from app.main import create_app
from app.media.library import InMemoryMediaStore
from app.repositories.conversations import InMemoryConversationStore
from app.whatsapp.payloads import parse_webhook
from app.wiring import build_services
from tests.whatsapp.conftest import load

KEY = "internal-test-key"


def settings(tmp_path, **kw) -> Settings:
    base = dict(_env_file=None, app_env="test", use_fake_clients=True, turn_handler="none",
                media_dir=tmp_path, bot_internal_key=KEY, run_jobs=False)  # fmt: skip
    base.update(kw)
    return Settings(**base)


def client(s: Settings) -> TestClient:
    def factory(st, session_factory):
        return build_services(st, build_clients(st, None), None,
                              conversations=InMemoryConversationStore(),
                              media_store=InMemoryMediaStore(), debounce_seconds=0.01)  # fmt: skip

    return TestClient(create_app(s, services_factory=factory))


H = {"X-Internal-Key": KEY, "X-Owner-Name": "wafaa"}


def test_internal_key(tmp_path):
    with client(settings(tmp_path)) as c:
        assert c.get("/owner/alerts").status_code == 401
        assert c.get("/owner/alerts", headers={"X-Internal-Key": "wrong"}).status_code == 401
        assert c.get("/owner/alerts", headers=H).json() == []
    with client(settings(tmp_path, bot_internal_key=None)) as c:
        assert c.get("/owner/alerts").status_code == 503  # never open outside dev
    with client(settings(tmp_path, bot_internal_key=None, app_env="dev")) as c:
        assert c.get("/owner/alerts").status_code == 200


def test_alert_flow_over_http(tmp_path):
    with client(settings(tmp_path)) as c:
        store = c.app.state.services.conversations

        async def setup():
            conv = await store.get_or_create("+96550000000", "Salwa")
            await store.set_fields(conv.id, mode="waiting_owner")
            return conv, await store.create_alert(conv.id, EscalationReason.UNDER_24H, "باكر")

        conv, alert_id = c.portal.call(setup)
        [row] = c.get("/owner/alerts", headers=H).json()
        assert row["id"] == str(alert_id) and row["phone"] == "+96550000000"

        r = c.post(f"/owner/alerts/{alert_id}/approve", json={"note": "تمام"}, headers=H)
        assert r.status_code == 200 and r.json()["mode"] == "bot"
        a = c.portal.call(store.get_alert, alert_id)
        assert a.resolved_by == "wafaa" and a.owner_note == "تمام"
        assert c.post(f"/owner/alerts/{alert_id}/approve", json={}, headers=H).status_code == 409

        assert c.get("/owner/alerts?status=all", headers=H).json()[0]["status"] == "approved"
        [conv_row] = c.get("/owner/conversations", headers=H).json()
        assert conv_row["mode"] == "bot"
        view = c.get(f"/owner/conversations/{conv.id}", headers=H).json()
        assert set(view) == {"conversation", "messages", "alerts", "holds", "tool_log"}

        assert c.post(f"/owner/conversations/{conv.id}/takeover", headers=H).json() == {
            "mode": "human"
        }
        assert c.post(f"/owner/conversations/{conv.id}/handback", json={}, headers=H).json() == {
            "mode": "bot"
        }


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("get", "/owner/conversations/00000000-0000-0000-0000-000000000000", None, 404),
        ("post", "/owner/alerts/00000000-0000-0000-0000-000000000000/reject", {}, 404),
        ("post", "/owner/messages/00000000-0000-0000-0000-000000000000/approve", {}, 404),
        ("post", "/owner/messages/00000000-0000-0000-0000-000000000000/feedback", {"rating": 2}, 422),
        ("post", "/owner/conversations/not-a-uuid/takeover", None, 422),
    ],
)  # fmt: skip
def test_errors(tmp_path, method, path, body, status):
    with client(settings(tmp_path)) as c:
        kw = {"json": body} if body is not None else {}
        assert getattr(c, method)(path, headers=H, **kw).status_code == status


def test_jobs_can_be_switched_off_and_on(tmp_path):
    with client(settings(tmp_path)) as c:
        assert c.app.state.services.jobs.jobs == []
    with client(settings(tmp_path, run_jobs=True)) as c:
        assert [j.name for j in c.app.state.services.jobs.jobs] == [
            "owner_alerts", "holds", "hold_conversion_backup_poll"]  # fmt: skip
        assert c.app.state.services.listener is None  # fake clients: no LISTEN


async def test_owner_number_never_gets_a_bot_reply(tmp_path):
    s = settings(tmp_path, owner_whatsapp_number="96550000000")  # the payload's sender

    class Recorder:
        turns = []

        async def __call__(self, conv, msgs):
            self.turns.append(conv)

    services = build_services(s, build_clients(s, None), None,
                              conversations=InMemoryConversationStore(),
                              media_store=InMemoryMediaStore(), debounce_seconds=0.01)  # fmt: skip
    services.ingest.turn_handler = Recorder()
    await services.ingest.handle_batch(parse_webhook(load("text")))
    await services.ingest.debouncer.drain()
    assert Recorder.turns == [] and len(services.conversations.messages) == 1


def test_active_holds_for_the_dashboard(tmp_path):
    from datetime import UTC, date, datetime, timedelta
    from uuid import uuid4

    from app.domain.enums import HoldStatus, HoldType, Slot
    from app.repositories.bot_holds import BotHold

    with client(settings(tmp_path)) as c:
        services = c.app.state.services

        async def setup():
            conv = await services.conversations.get_or_create("+96550000000", "Salwa")
            holds = services.parts.holds
            await holds.add(BotHold(uuid4(), conv.id, "product-8811192189125",
                                    date(2026, 12, 20), Slot.EVENING, HoldType.PAYMENT,
                                    HoldStatus.ACTIVE, datetime.now(UTC) + timedelta(hours=2)))  # fmt: skip

        c.portal.call(setup)
        [h] = c.get("/owner/holds", headers=H).json()
        assert h["customer_name"] == "Salwa" and h["package"] == "ضيافة ليلي كيك"
        assert h["hold_type"] == "payment" and h["booking_date"] == "2026-12-20"


def test_temporary_rules_over_http(tmp_path):
    with client(settings(tmp_path)) as c:
        r = c.post("/owner/rules", json={"kind": "pause_deema"}, headers=H)
        assert r.status_code == 200 and r.json()["label"].startswith("Deema paused")
        rid = r.json()["id"]
        r = c.post("/owner/rules", json={"kind": "note", "value": {"text": "تأخير بالجهراء"},
                                         "ends_at": "2099-01-01T18:00:00+03:00"}, headers=H)  # fmt: skip
        assert r.status_code == 200
        assert c.post("/owner/rules", json={"kind": "pause_package", "value": {"package": "x"}},
                      headers=H).status_code == 422  # fmt: skip
        view = c.get("/owner/rules", headers=H).json()
        assert [x["kind"] for x in view["active"]] == ["pause_deema", "note"]
        assert {
            "key": "ice_cream",
            "name_ar": "ضيافة الآيس كريم",
            "name_en": "Ice Cream Catering",
        } in view["packages"]
        assert c.post(f"/owner/rules/{rid}/cancel", headers=H).json()["cancelled_by"] == "wafaa"
        assert c.post(f"/owner/rules/{rid}/cancel", headers=H).status_code == 404
        assert c.get("/owner/rules").status_code == 401
