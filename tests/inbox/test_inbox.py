"""The AI Inbox web app: login, lockout, session cookie, CSRF header, security headers, every
owner action through the session, stats, the draft/auto switch, customer files."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clients.factory import build_clients
from app.config import Settings
from app.domain.enums import EscalationReason
from app.inbox.auth import InboxAuth, check_password, hash_password, parse_users
from app.main import create_app
from app.media.library import InMemoryMediaStore
from app.repositories.conversations import InMemoryConversationStore
from app.wiring import build_services

PASSWORD = "correct horse battery"
USERS = f"wafaa:{hash_password(PASSWORD)};team:{hash_password('another long one')}"
H = {"X-Requested-With": "lily-inbox"}


def make(tmp_path, **kw) -> TestClient:
    base = dict(_env_file=None, app_env="staging", use_fake_clients=True, turn_handler="none",
                media_dir=tmp_path, bot_internal_key="internal-key", run_jobs=False,
                inbox_users=USERS)  # fmt: skip
    base.update(kw)
    s = Settings(**base)

    def factory(st, session_factory):
        return build_services(st, build_clients(st, None), None,
                              conversations=InMemoryConversationStore(),
                              media_store=InMemoryMediaStore(), debounce_seconds=0.01)  # fmt: skip

    return TestClient(create_app(s, services_factory=factory), base_url="https://testserver")


def login(c, user="wafaa", password=PASSWORD):
    return c.post("/inbox/api/login", json={"username": user, "password": password})


# ---- passwords ----------------------------------------------------------------------------
def test_password_hashing_and_users():
    h = hash_password("secret-secret")
    assert h.startswith("scrypt$") and check_password("secret-secret", h)
    assert not check_password("wrong", h) and not check_password("x", "garbage")
    assert hash_password("a") != hash_password("a")  # salted
    assert parse_users(" a:scrypt$x$y ; b:scrypt$z$w ;bad") == {
        "a": "scrypt$x$y",
        "b": "scrypt$z$w",
    }


def test_session_tokens():
    now = [1000.0]
    auth = InboxAuth({"wafaa": "x"}, b"k" * 32, clock=lambda: now[0])
    token = auth.issue("wafaa")
    assert auth.verify(token) == "wafaa"
    assert auth.verify(token[:-2] + "xx") is None  # tampered
    assert InboxAuth({"wafaa": "x"}, b"other-key", clock=lambda: now[0]).verify(token) is None
    assert InboxAuth({}, b"k" * 32, clock=lambda: now[0]).verify(token) is None  # user removed
    now[0] += 12 * 3600 + 1
    assert auth.verify(token) is None  # expired


# ---- pages ----------------------------------------------------------------------------------
def test_page_and_static_files_with_security_headers(tmp_path):
    with make(tmp_path) as c:
        r = c.get("/inbox")
        assert r.status_code == 200 and "Lily Inbox" in r.text
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"
        for name in ("app.js", "app.css", "icon.svg", "manifest.webmanifest"):
            assert c.get(f"/inbox/static/{name}").status_code == 200
        assert c.get("/inbox/static/../../app/config.py").status_code == 404
        assert c.get("/inbox/static/secret.txt").status_code == 404


# ---- login ----------------------------------------------------------------------------------
def test_login_session_logout(tmp_path):
    with make(tmp_path) as c:
        assert c.get("/inbox/api/me").status_code == 401
        assert c.get("/inbox/api/alerts").status_code == 401
        assert login(c, password="wrong").status_code == 401
        assert login(c, user="nobody").status_code == 401
        r = login(c)
        assert r.status_code == 200 and r.json() == {"user": "wafaa"}
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
        assert c.get("/inbox/api/me").json() == {"user": "wafaa"}
        assert c.get("/inbox/api/alerts").json() == []
        c.post("/inbox/api/logout", headers=H)
        assert c.get("/inbox/api/me").status_code == 401


def test_lockout_after_five_failures(tmp_path):
    with make(tmp_path) as c:
        for _ in range(5):
            assert login(c, password="nope").status_code == 401
        r = login(c)  # even the right password waits now
        assert r.status_code == 429 and "minutes" in r.json()["detail"]


def test_not_configured(tmp_path):
    with make(tmp_path, inbox_users=None) as c:
        assert login(c).status_code == 503


def test_post_needs_the_app_header(tmp_path):
    with make(tmp_path) as c:
        login(c)
        assert c.post("/inbox/api/rules", json={"kind": "pause_deema"}).status_code == 403
        r = c.post("/inbox/api/rules", json={"kind": "pause_deema"}, headers=H)
        assert r.status_code == 200 and r.json()["created_by"] == "wafaa"  # the logged-in user


def test_the_session_is_not_the_owner_key(tmp_path):
    with make(tmp_path) as c:
        login(c)
        assert c.get("/owner/alerts").status_code == 401  # /owner still needs X-Internal-Key
        assert c.get("/owner/alerts", headers={"X-Internal-Key": "internal-key"}).status_code == 200


# ---- features through the session ---------------------------------------------------------
def test_owner_actions_as_the_logged_in_user(tmp_path):
    with make(tmp_path) as c:
        login(c)
        store = c.app.state.services.conversations

        async def setup():
            conv = await store.get_or_create("+96550000000", "Salwa")
            await store.set_fields(conv.id, mode="waiting_owner")
            return conv, await store.create_alert(conv.id, EscalationReason.UNDER_24H, "باكر")

        conv, alert_id = c.portal.call(setup)
        [row] = c.get("/inbox/api/conversations").json()
        assert row["open_alerts"] == 1
        r = c.post(f"/inbox/api/alerts/{alert_id}/approve", json={"note": "تمام"}, headers=H)
        assert r.status_code == 200
        assert c.portal.call(store.get_alert, alert_id).resolved_by == "wafaa"
        view = c.get(f"/inbox/api/conversations/{conv.id}").json()
        assert view["conversation"]["mode"] == "bot"


def test_stats(tmp_path):
    with make(tmp_path) as c:
        login(c)
        st = c.get("/inbox/api/stats").json()
        for key in ("chats_today", "open_alerts", "drafts_waiting", "ai_cost_this_month_usd",
                    "paid_whatsapp_bookings_this_month", "alerts_30_days"):  # fmt: skip
            assert key in st
        assert st["ai_cost_this_month_usd"] == 0


def test_draft_auto_switch_takes_effect_at_once(tmp_path):
    with make(tmp_path) as c:
        login(c)
        assert c.get("/inbox/api/settings").json()["editable"]["bot_mode"]["value"] == "draft"
        r = c.post("/inbox/api/settings", json={"key": "bot_mode", "value": "auto"}, headers=H)
        assert r.status_code == 200 and r.json()["editable"]["bot_mode"]["value"] == "auto"
        deps = c.portal.call(c.app.state.services.parts.deps)
        assert deps.catalog.settings["bot_mode"] == "auto"  # cache refreshed, no 1-hour wait
        bad = [{"key": "bot_mode", "value": "chaos"}, {"key": "model_main", "value": "x"}]
        for body in bad:
            assert c.post("/inbox/api/settings", json=body, headers=H).status_code == 422


def test_customer_files_only_from_the_inbound_folder(tmp_path):
    with make(tmp_path) as c:
        login(c)
        store = c.app.state.services.conversations
        inbound = tmp_path / "inbound" / "x"
        inbound.mkdir(parents=True)
        (inbound / "receipt.jpg").write_bytes(b"\xff\xd8jpeg")
        outside = tmp_path / "secret.txt"
        outside.write_text("no")

        async def setup():
            conv = await store.get_or_create("+96550000000", "Salwa")
            ok = await store.add_message(
                conv.id, "in", "image", wa_message_id="w1", local_file=str(inbound / "receipt.jpg")
            )
            bad = await store.add_message(
                conv.id, "in", "image", wa_message_id="w2", local_file=str(outside)
            )
            return ok.id, bad.id

        ok, bad = c.portal.call(setup)
        r = c.get(f"/inbox/api/messages/{ok}/file")
        assert r.status_code == 200 and r.content == b"\xff\xd8jpeg"
        assert c.get(f"/inbox/api/messages/{bad}/file").status_code == 404
        assert c.get(f"/inbox/api/messages/{uuid4()}/file").status_code == 404


@pytest.mark.parametrize(
    "path", ["/inbox/api/stats", "/inbox/api/settings", "/inbox/api/holds", "/inbox/api/rules"]
)
def test_every_read_needs_login(tmp_path, path):
    with make(tmp_path) as c:
        assert c.get(path).status_code == 401


def test_snapshot_is_one_request_for_the_header(tmp_path):
    with make(tmp_path) as c:
        login(c)
        c.post("/inbox/api/rules", json={"kind": "pause_deema"}, headers=H)
        snap = c.get("/inbox/api/snapshot").json()
        assert snap["alerts"] == [] and snap["bot_mode"] == "draft"
        assert [r["kind"] for r in snap["rules"]] == ["pause_deema"]
