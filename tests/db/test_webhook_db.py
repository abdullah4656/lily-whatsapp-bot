"""Full stack: real app wiring (Postgres stores), fake WhatsApp client, signed webhook → echo."""

import asyncio
import hashlib
import hmac
import json
import random

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.main import create_app
from tests.db.conftest import BOT_URL
from tests.whatsapp.conftest import load


def test_webhook_to_echo_on_postgres(tmp_path):
    phone_digits = f"9657{random.randint(1000000, 9999999)}"
    body = load("two_messages")
    for m in body["entry"][0]["changes"][0]["value"]["messages"]:
        m["from"] = phone_digits
        m["id"] = f"{m['id']}.{phone_digits}"
    body["entry"][0]["changes"][0]["value"]["contacts"][0]["wa_id"] = phone_digits
    raw = json.dumps(body, ensure_ascii=False).encode()
    sig = "sha256=" + hmac.new(b"secret", raw, hashlib.sha256).hexdigest()

    settings = Settings(_env_file=None, app_env="test", use_fake_clients=True, turn_handler="echo",
                        database_url=BOT_URL, media_dir=tmp_path, whatsapp_app_secret="secret")  # fmt: skip
    with TestClient(create_app(settings)) as c:
        assert c.get("/health").json()["database"] == "ok"
        assert (
            c.post(
                "/webhook/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig}
            ).status_code
            == 200
        )
        c.portal.call(c.app.state.services.ingest.debouncer.drain)
        sent = c.app.state.services.clients.whatsapp.sent

    assert len(sent) == 1 and "أبي ضيافة موج" in sent[0].payload["text"]

    async def rows():
        engine = create_async_engine(BOT_URL, connect_args={"statement_cache_size": 0})
        async with engine.begin() as conn:
            out = (await conn.execute(text(
                "select m.direction, m.wa_status from bot.messages m join bot.conversations c on c.id = m.conversation_id "
                "where c.phone = :p order by m.created_at"), {"p": "+" + phone_digits})).all()  # fmt: skip
            await conn.execute(
                text("delete from bot.conversations where phone = :p"), {"p": "+" + phone_digits}
            )
        await engine.dispose()
        return out

    assert [tuple(r) for r in asyncio.run(rows())] == [
        ("in", None),
        ("in", None),
        ("out", "accepted"),
    ]
