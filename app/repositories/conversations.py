"""Conversations, messages and owner alerts (schema bot)."""

from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text as _sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import EscalationReason

# Delivery statuses only move forward; 'failed' always wins.
_STATUS_RANK = {None: 0, "accepted": 1, "sent": 2, "delivered": 3, "read": 4, "failed": 5}


@dataclass(frozen=True)
class Conversation:
    id: UUID
    phone: str
    customer_name: str | None = None
    language: str = "ar"
    mode: str = "bot"
    role: str = "customer"
    stage: str = "new"
    booking_draft: dict[str, Any] = field(default_factory=dict)
    active_hold_id: UUID | None = None
    last_customer_msg_at: datetime | None = None
    last_bot_msg_at: datetime | None = None
    linked_conversation_id: UUID | None = None  # gift recipient ↔ sender (§14.8)


@dataclass(frozen=True)
class StoredMessage:
    id: UUID
    conversation_id: UUID
    direction: str  # in | out
    kind: str
    text: str | None = None
    media_id: str | None = None
    wa_message_id: str | None = None
    is_draft: bool = False
    wa_status: str | None = None
    local_file: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    author: str | None = None  # outbound: bot | owner | system
    reply_to: str | None = None  # inbound reply: "image:<media_id>" or "text:<quoted text>"


@dataclass(frozen=True)
class Alert:
    id: UUID
    conversation_id: UUID
    reason: str
    blocking: bool
    summary: str
    status: str = "open"
    owner_note: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = field(default_factory=dict)
    owner_notified_at: datetime | None = None
    owner_reminded_at: datetime | None = None
    customer_notified_at: datetime | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None


ALERT_SETTABLE = {
    "status", "owner_note", "owner_notified_at", "owner_reminded_at", "customer_notified_at",
    "resolved_by", "resolved_at",
}  # fmt: skip


class ConversationStore(ABC):
    @abstractmethod
    async def get_or_create(self, phone: str, name: str | None = None) -> Conversation: ...

    @abstractmethod
    async def get(self, conversation_id: UUID) -> Conversation | None: ...

    @abstractmethod
    async def get_many(self, ids: list[UUID]) -> dict[UUID, Conversation]:
        """Several conversations in one round trip (Inbox lists)."""

    @abstractmethod
    async def add_message(
        self,
        conversation_id: UUID,
        direction: str,
        kind: str,
        text: str | None = None,
        media_id: str | None = None,
        wa_message_id: str | None = None,
        is_draft: bool = False,
        local_file: str | None = None,
        wa_status: str | None = None,
        created_at: datetime | None = None,
        author: str | None = None,
        reply_to: str | None = None,
    ) -> StoredMessage | None:
        """None when wa_message_id was already stored (duplicate webhook delivery)."""

    @abstractmethod
    async def get_by_wa_id(self, wa_message_id: str) -> StoredMessage | None:
        """The stored message with this WhatsApp id (what a customer's reply quotes)."""

    @abstractmethod
    async def update_message(self, message_id: UUID, **fields: Any) -> None: ...

    @abstractmethod
    async def set_status_by_wa_id(
        self, wa_message_id: str, status: str, errors: list | None = None
    ) -> bool: ...

    @abstractmethod
    async def touch(
        self,
        conversation_id: UUID,
        customer_at: datetime | None = None,
        bot_at: datetime | None = None,
    ) -> None: ...

    @abstractmethod
    async def unanswered(self, conversation_id: UUID) -> list[StoredMessage]:
        """Inbound messages after the last sent (non-draft) outbound message, oldest first."""

    @abstractmethod
    async def recent_messages(self, conversation_id: UUID, limit: int) -> list[StoredMessage]: ...

    @abstractmethod
    async def pending_turns(self, since: datetime) -> list[UUID]:
        """Conversations (not in human mode) whose last customer message since `since` is unanswered."""

    @abstractmethod
    async def set_fields(self, conversation_id: UUID, **fields: Any) -> None:
        """mode, stage, language, booking_draft, active_hold_id, customer_name."""

    @abstractmethod
    async def create_alert(
        self,
        conversation_id: UUID,
        reason: EscalationReason,
        summary: str,
        payload: dict | None = None,
    ) -> UUID: ...

    @abstractmethod
    async def alerts_for(self, conversation_id: UUID, limit: int = 20) -> list[Alert]:
        """Most recent first."""

    # ---- owner side (Phase 5) ----------------------------------------------------
    @abstractmethod
    async def get_alert(self, alert_id: UUID) -> Alert | None: ...

    @abstractmethod
    async def list_alerts(self, status: str | None = "open", limit: int = 200) -> list[Alert]:
        """Most recent first; status None = all."""

    @abstractmethod
    async def update_alert(self, alert_id: UUID, **fields: Any) -> None: ...

    @abstractmethod
    async def get_message(self, message_id: UUID) -> StoredMessage | None: ...

    @abstractmethod
    async def delete_draft(self, message_id: UUID) -> bool: ...

    @abstractmethod
    async def list_drafts(self, limit: int = 200) -> list[StoredMessage]:
        """Pending drafts, oldest first."""

    @abstractmethod
    async def list_conversations(
        self, limit: int = 50, mode: str | None = None
    ) -> list[Conversation]:
        """Most recently active first."""

    @abstractmethod
    async def add_feedback(
        self, message_id: UUID, rating: int, note: str | None, created_by: str | None
    ) -> None: ...


# ---------------------------------------------------------------------------- memory
class InMemoryConversationStore(ConversationStore):
    def __init__(self) -> None:
        self.conversations: dict[UUID, Conversation] = {}
        self.messages: dict[UUID, StoredMessage] = {}
        self.alerts: list[dict[str, Any]] = []
        self.feedback: list[dict[str, Any]] = []

    async def get_or_create(self, phone: str, name: str | None = None) -> Conversation:
        for c in self.conversations.values():
            if c.phone == phone:
                if name and not c.customer_name:
                    c = replace(c, customer_name=name)
                    self.conversations[c.id] = c
                return c
        c = Conversation(id=uuid.uuid4(), phone=phone, customer_name=name)
        self.conversations[c.id] = c
        return c

    async def get(self, conversation_id: UUID) -> Conversation | None:
        return self.conversations.get(conversation_id)

    async def get_many(self, ids: list[UUID]) -> dict[UUID, Conversation]:
        return {i: self.conversations[i] for i in ids if i in self.conversations}

    async def add_message(self, conversation_id, direction, kind, text=None, media_id=None,
                          wa_message_id=None, is_draft=False, local_file=None, wa_status=None,
                          created_at=None, author=None, reply_to=None) -> StoredMessage | None:  # fmt: skip
        if wa_message_id and any(m.wa_message_id == wa_message_id for m in self.messages.values()):
            return None
        m = StoredMessage(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            direction=direction,
            kind=kind,
            text=text,
            media_id=media_id,
            wa_message_id=wa_message_id,
            is_draft=is_draft,
            wa_status=wa_status,
            local_file=local_file,
            created_at=created_at or datetime.now(UTC),
            author=author,
            reply_to=reply_to,
        )
        self.messages[m.id] = m
        return m

    async def get_by_wa_id(self, wa_message_id: str) -> StoredMessage | None:
        return next((m for m in self.messages.values() if m.wa_message_id == wa_message_id), None)

    async def update_message(self, message_id: UUID, **fields: Any) -> None:
        fields.pop("wa_error", None)
        self.messages[message_id] = replace(self.messages[message_id], **fields)

    async def set_status_by_wa_id(
        self, wa_message_id: str, status: str, errors: list | None = None
    ) -> bool:
        for m in self.messages.values():
            if m.wa_message_id == wa_message_id:
                if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(m.wa_status, 0):
                    self.messages[m.id] = replace(m, wa_status=status)
                return True
        return False

    async def touch(self, conversation_id, customer_at=None, bot_at=None) -> None:
        c = self.conversations[conversation_id]
        if customer_at:
            c = replace(c, last_customer_msg_at=customer_at)
        if bot_at:
            c = replace(c, last_bot_msg_at=bot_at)
        self.conversations[conversation_id] = c

    def _for(self, conversation_id: UUID) -> list[StoredMessage]:
        return sorted(
            (m for m in self.messages.values() if m.conversation_id == conversation_id),
            key=lambda m: m.created_at,
        )

    async def unanswered(self, conversation_id: UUID) -> list[StoredMessage]:
        msgs = self._for(conversation_id)
        last_out = max(
            (i for i, m in enumerate(msgs) if m.direction == "out" and not m.is_draft), default=-1
        )
        return [m for m in msgs[last_out + 1 :] if m.direction == "in"]

    async def recent_messages(self, conversation_id: UUID, limit: int) -> list[StoredMessage]:
        return self._for(conversation_id)[-limit:]

    async def pending_turns(self, since: datetime) -> list[UUID]:
        out = []
        for c in self.conversations.values():
            if c.mode == "human" or not c.last_customer_msg_at or c.last_customer_msg_at < since:
                continue
            if c.last_bot_msg_at is None or c.last_bot_msg_at < c.last_customer_msg_at:
                out.append(c.id)
        return out

    async def set_fields(self, conversation_id: UUID, **fields: Any) -> None:
        self.conversations[conversation_id] = replace(self.conversations[conversation_id], **fields)

    async def create_alert(self, conversation_id, reason, summary, payload=None) -> UUID:
        alert_id = uuid.uuid4()
        self.alerts.append({
            "id": alert_id, "conversation_id": conversation_id, "reason": reason.value,
            "blocking": reason.is_blocking, "summary": summary, "payload": payload or {},
            "status": "open", "owner_note": None, "created_at": datetime.now(UTC),
            **{k: None for k in ALERT_SETTABLE - {"status", "owner_note"}},
        })  # fmt: skip
        return alert_id

    @staticmethod
    def _alert(a: dict[str, Any]) -> Alert:
        return Alert(**{k: v for k, v in a.items() if k in Alert.__dataclass_fields__})

    async def alerts_for(self, conversation_id: UUID, limit: int = 20) -> list[Alert]:
        rows = [a for a in self.alerts if a["conversation_id"] == conversation_id]
        rows.sort(key=lambda a: a["created_at"], reverse=True)
        return [self._alert(a) for a in rows[:limit]]

    async def get_alert(self, alert_id: UUID) -> Alert | None:
        return next((self._alert(a) for a in self.alerts if a["id"] == alert_id), None)

    async def list_alerts(self, status: str | None = "open", limit: int = 200) -> list[Alert]:
        rows = [a for a in self.alerts if status is None or a["status"] == status]
        rows.sort(key=lambda a: a["created_at"], reverse=True)
        return [self._alert(a) for a in rows[:limit]]

    async def update_alert(self, alert_id: UUID, **fields: Any) -> None:
        bad = set(fields) - ALERT_SETTABLE
        if bad:
            raise ValueError(f"cannot update {bad}")
        next(a for a in self.alerts if a["id"] == alert_id).update(fields)

    async def get_message(self, message_id: UUID) -> StoredMessage | None:
        return self.messages.get(message_id)

    async def delete_draft(self, message_id: UUID) -> bool:
        m = self.messages.get(message_id)
        if m is None or not m.is_draft:
            return False
        del self.messages[message_id]
        return True

    async def list_drafts(self, limit: int = 200) -> list[StoredMessage]:
        drafts = sorted(
            (m for m in self.messages.values() if m.is_draft), key=lambda m: m.created_at
        )
        return drafts[:limit]

    async def list_conversations(self, limit=50, mode=None) -> list[Conversation]:
        floor = datetime.min.replace(tzinfo=UTC)
        rows = [c for c in self.conversations.values() if mode is None or c.mode == mode]
        rows.sort(key=lambda c: max(c.last_customer_msg_at or floor, c.last_bot_msg_at or floor),
                  reverse=True)  # fmt: skip
        return rows[:limit]

    async def add_feedback(self, message_id, rating, note, created_by) -> None:
        self.feedback.append({"message_id": message_id, "rating": rating, "note": note,
                              "created_by": created_by})  # fmt: skip


# -------------------------------------------------------------------------- postgres
_CONV_COLS = (
    "id, phone, customer_name, language, mode, role, stage, booking_draft, active_hold_id, "
    "last_customer_msg_at, last_bot_msg_at, linked_conversation_id"
)
_MSG_COLS = (
    "id, conversation_id, direction, kind, text, media_id, wa_message_id, is_draft, wa_status, "
    "local_file, created_at, author, reply_to"
)
_SETTABLE = {
    "mode", "stage", "language", "booking_draft", "active_hold_id", "customer_name", "role",
    "linked_conversation_id",
}  # fmt: skip
_ALERT_COLS = (
    "id, conversation_id, reason, blocking, summary, status, owner_note, created_at, payload, "
    "owner_notified_at, owner_reminded_at, customer_notified_at, resolved_by, resolved_at"
)
_MSG_SETTABLE = {
    "text",
    "local_file",
    "wa_status",
    "wa_error",
    "wa_message_id",
    "is_draft",
    "media_id",
}


def _conv(r) -> Conversation:
    d = dict(r._mapping)
    if isinstance(d["booking_draft"], str):
        d["booking_draft"] = json.loads(d["booking_draft"])
    return Conversation(**d)


def _msg(r) -> StoredMessage:
    return StoredMessage(**dict(r._mapping))


class PostgresConversationStore(ConversationStore):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def get_or_create(self, phone: str, name: str | None = None) -> Conversation:
        sql = _sql(
            f"insert into bot.conversations (phone, customer_name) values (:p, :n) "
            f"on conflict (phone) do update set customer_name = coalesce(bot.conversations.customer_name, excluded.customer_name), "
            f"updated_at = now() returning {_CONV_COLS}"
        )
        async with self._sessions() as s, s.begin():
            return _conv((await s.execute(sql, {"p": phone, "n": name})).one())

    async def get(self, conversation_id: UUID) -> Conversation | None:
        async with self._sessions() as s:
            r = (
                await s.execute(
                    _sql(f"select {_CONV_COLS} from bot.conversations where id = :i"),
                    {"i": conversation_id},
                )
            ).first()
        return _conv(r) if r else None

    async def get_many(self, ids: list[UUID]) -> dict[UUID, Conversation]:
        if not ids:
            return {}
        async with self._sessions() as s:
            rows = (await s.execute(
                _sql(f"select {_CONV_COLS} from bot.conversations where id = any(:ids)"),
                {"ids": list(set(ids))})).all()  # fmt: skip
        return {c.id: c for c in map(_conv, rows)}

    async def add_message(self, conversation_id, direction, kind, text=None, media_id=None,
                          wa_message_id=None, is_draft=False, local_file=None, wa_status=None,
                          created_at=None, author=None, reply_to=None) -> StoredMessage | None:  # fmt: skip
        sql = _sql(
            "insert into bot.messages (conversation_id, direction, kind, text, media_id, wa_message_id, "
            "is_draft, local_file, wa_status, created_at, author, reply_to) values (:c, :d, :k, :t, :m, "
            ":w, :dr, :lf, :ws, coalesce(:at, now()), :au, :rt) on conflict (wa_message_id) do nothing "
            f"returning {_MSG_COLS}"
        )
        params = {"c": conversation_id, "d": direction, "k": kind, "t": text, "m": media_id,
                  "w": wa_message_id, "dr": is_draft, "lf": local_file, "ws": wa_status, "at": created_at,
                  "au": author, "rt": reply_to}  # fmt: skip
        async with self._sessions() as s, s.begin():
            r = (await s.execute(sql, params)).first()
        return _msg(r) if r else None

    async def get_by_wa_id(self, wa_message_id: str) -> StoredMessage | None:
        async with self._sessions() as s:
            r = (await s.execute(
                _sql(f"select {_MSG_COLS} from bot.messages where wa_message_id = :w"),
                {"w": wa_message_id})).first()  # fmt: skip
        return _msg(r) if r else None

    async def update_message(self, message_id: UUID, **fields: Any) -> None:
        bad = set(fields) - _MSG_SETTABLE
        if bad:
            raise ValueError(f"cannot update {bad}")
        if "wa_error" in fields:
            fields["wa_error"] = json.dumps(fields["wa_error"])
        sets = ", ".join(
            f"{k} = cast(:{k} as jsonb)" if k == "wa_error" else f"{k} = :{k}" for k in fields
        )
        async with self._sessions() as s, s.begin():
            await s.execute(
                _sql(f"update bot.messages set {sets} where id = :id"), {**fields, "id": message_id}
            )

    async def set_status_by_wa_id(
        self, wa_message_id: str, status: str, errors: list | None = None
    ) -> bool:
        rank_sql = " ".join(f"when '{k}' then {v}" for k, v in _STATUS_RANK.items() if k)
        sql = _sql(
            "update bot.messages set wa_status = :s, wa_error = coalesce(cast(:e as jsonb), wa_error) "
            "where wa_message_id = :w and "
            f"(case :s {rank_sql} else 0 end) > (case coalesce(wa_status, '') {rank_sql} else 0 end)"
        )
        async with self._sessions() as s, s.begin():
            res = await s.execute(
                sql, {"s": status, "e": json.dumps(errors) if errors else None, "w": wa_message_id}
            )
            if res.rowcount:
                return True
            return bool(
                await s.scalar(
                    _sql("select 1 from bot.messages where wa_message_id = :w"),
                    {"w": wa_message_id},
                )
            )

    async def touch(self, conversation_id, customer_at=None, bot_at=None) -> None:
        sql = _sql(
            "update bot.conversations set "
            "last_customer_msg_at = greatest(last_customer_msg_at, cast(:ca as timestamptz)), "
            "last_bot_msg_at = greatest(last_bot_msg_at, cast(:ba as timestamptz)), updated_at = now() "
            "where id = :i"
        )
        async with self._sessions() as s, s.begin():
            await s.execute(sql, {"ca": customer_at, "ba": bot_at, "i": conversation_id})

    async def unanswered(self, conversation_id: UUID) -> list[StoredMessage]:
        sql = _sql(
            f"select {_MSG_COLS} from bot.messages m where m.conversation_id = :c and m.direction = 'in' "
            "and m.created_at > coalesce((select max(created_at) from bot.messages o where o.conversation_id = :c "
            "and o.direction = 'out' and not o.is_draft), '-infinity') order by m.created_at"
        )
        async with self._sessions() as s:
            return [_msg(r) for r in (await s.execute(sql, {"c": conversation_id})).all()]

    async def recent_messages(self, conversation_id: UUID, limit: int) -> list[StoredMessage]:
        sql = _sql(
            f"select * from (select {_MSG_COLS} from bot.messages where conversation_id = :c "
            "order by created_at desc limit :l) x order by created_at"
        )
        async with self._sessions() as s:
            return [
                _msg(r) for r in (await s.execute(sql, {"c": conversation_id, "l": limit})).all()
            ]

    async def pending_turns(self, since: datetime) -> list[UUID]:
        sql = _sql(
            "select id from bot.conversations where mode <> 'human' and last_customer_msg_at >= :since "
            "and (last_bot_msg_at is null or last_bot_msg_at < last_customer_msg_at)"
        )
        async with self._sessions() as s:
            return [r[0] for r in (await s.execute(sql, {"since": since})).all()]

    async def set_fields(self, conversation_id: UUID, **fields: Any) -> None:
        bad = set(fields) - _SETTABLE
        if bad:
            raise ValueError(f"cannot set {bad}")
        if "booking_draft" in fields:
            fields["booking_draft"] = json.dumps(fields["booking_draft"], ensure_ascii=False)
        sets = ", ".join(
            f"{k} = cast(:{k} as jsonb)" if k == "booking_draft" else f"{k} = :{k}" for k in fields
        )
        async with self._sessions() as s, s.begin():
            await s.execute(
                _sql(f"update bot.conversations set {sets}, updated_at = now() where id = :id"),
                {**fields, "id": conversation_id},
            )

    async def create_alert(self, conversation_id, reason, summary, payload=None) -> UUID:
        sql = _sql(
            "insert into bot.owner_alerts (conversation_id, reason, blocking, summary, payload) "
            "values (:c, :r, :b, :s, cast(:p as jsonb)) returning id"
        )
        async with self._sessions() as s, s.begin():
            return await s.scalar(sql, {
                "c": conversation_id, "r": reason.value, "b": reason.is_blocking,
                "s": summary, "p": json.dumps(payload or {}, ensure_ascii=False),
            })  # fmt: skip

    async def _alerts(self, where: str, params: dict[str, Any]) -> list[Alert]:
        async with self._sessions() as s:
            rows = (await s.execute(_sql(f"select {_ALERT_COLS} from bot.owner_alerts {where}"),
                                    params)).all()  # fmt: skip
        return [Alert(**dict(r._mapping)) for r in rows]

    async def alerts_for(self, conversation_id: UUID, limit: int = 20) -> list[Alert]:
        return await self._alerts("where conversation_id = :c order by created_at desc limit :l",
                                  {"c": conversation_id, "l": limit})  # fmt: skip

    async def get_alert(self, alert_id: UUID) -> Alert | None:
        rows = await self._alerts("where id = :i", {"i": alert_id})
        return rows[0] if rows else None

    async def list_alerts(self, status: str | None = "open", limit: int = 200) -> list[Alert]:
        where = "where (cast(:s as text) is null or status = :s) order by created_at desc limit :l"
        return await self._alerts(where, {"s": status, "l": limit})

    async def update_alert(self, alert_id: UUID, **fields: Any) -> None:
        bad = set(fields) - ALERT_SETTABLE
        if bad or not fields:
            raise ValueError(f"cannot update {bad or 'nothing'}")
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        async with self._sessions() as s, s.begin():
            await s.execute(_sql(f"update bot.owner_alerts set {sets} where id = :id"),
                            {**fields, "id": alert_id})  # fmt: skip

    async def get_message(self, message_id: UUID) -> StoredMessage | None:
        async with self._sessions() as s:
            r = (await s.execute(_sql(f"select {_MSG_COLS} from bot.messages where id = :i"),
                                 {"i": message_id})).first()  # fmt: skip
        return _msg(r) if r else None

    async def delete_draft(self, message_id: UUID) -> bool:
        async with self._sessions() as s, s.begin():
            res = await s.execute(
                _sql("delete from bot.messages where id = :i and is_draft"), {"i": message_id}
            )
        return bool(res.rowcount)

    async def list_drafts(self, limit: int = 200) -> list[StoredMessage]:
        sql = _sql(
            f"select {_MSG_COLS} from bot.messages where is_draft order by created_at limit :l"
        )
        async with self._sessions() as s:
            return [_msg(r) for r in (await s.execute(sql, {"l": limit})).all()]

    async def list_conversations(self, limit=50, mode=None) -> list[Conversation]:
        sql = _sql(
            f"select {_CONV_COLS} from bot.conversations where (cast(:m as text) is null or mode = :m) "
            "order by greatest(last_customer_msg_at, last_bot_msg_at) desc nulls last limit :l"
        )
        async with self._sessions() as s:
            return [_conv(r) for r in (await s.execute(sql, {"m": mode, "l": limit})).all()]

    async def add_feedback(self, message_id, rating, note, created_by) -> None:
        sql = _sql("insert into bot.reply_feedback (message_id, rating, note, created_by) "
                   "values (:m, :r, :n, :c)")  # fmt: skip
        async with self._sessions() as s, s.begin():
            await s.execute(sql, {"m": message_id, "r": rating, "n": note, "c": created_by})
