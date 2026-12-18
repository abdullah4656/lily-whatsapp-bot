"""SQLAlchemy models for schema bot. Must match alembic/versions (checked by tests/db)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(schema="bot")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Catalog(Base):
    __tablename__ = "catalog"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    product_id: Mapped[str] = mapped_column(Text, unique=True)
    name_ar: Mapped[str] = mapped_column(Text)
    name_en: Mapped[str] = mapped_column(Text)
    shopify_product_id: Mapped[str | None] = mapped_column(Text)
    shopify_variant_id: Mapped[str | None] = mapped_column(Text)
    floor_rule: Mapped[str] = mapped_column(Text)
    auto_bookable: Mapped[bool] = mapped_column(Boolean, server_default="true")
    detail_media_id: Mapped[str | None] = mapped_column(Text)
    required_fields: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    sort_order: Mapped[int] = mapped_column(Integer, server_default="0")
    updated_at: Mapped[datetime] = _now()


class CatalogAddon(Base):
    __tablename__ = "catalog_addons"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    applies_to: Mapped[list[str]] = mapped_column(ARRAY(Text))
    name_ar: Mapped[str] = mapped_column(Text)
    name_en: Mapped[str] = mapped_column(Text)
    shopify_variant_id: Mapped[str | None] = mapped_column(Text)
    max_qty: Mapped[int | None] = mapped_column(Integer)
    escalate: Mapped[bool] = mapped_column(Boolean, server_default="false")
    notes: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = _now()


class AreaAlias(Base):
    __tablename__ = "area_aliases"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    delivery_zone_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    alias: Mapped[str] = mapped_column(Text, unique=True)


class Media(Base):
    __tablename__ = "media"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    file_name: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(Text)
    caption_ar: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    wa_media_id: Mapped[str | None] = mapped_column(Text)
    wa_media_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = _now()


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[uuid.UUID] = _uuid_pk()
    phone: Mapped[str] = mapped_column(Text, unique=True)
    customer_name: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str] = mapped_column(Text, server_default="ar")
    mode: Mapped[str] = mapped_column(Text, server_default="bot")
    role: Mapped[str] = mapped_column(Text, server_default="customer")
    linked_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.conversations.id", ondelete="SET NULL")
    )
    stage: Mapped[str] = mapped_column(Text, server_default="new")
    booking_draft: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    active_hold_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_customer_msg_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_bot_msg_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.conversations.id", ondelete="CASCADE")
    )
    direction: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    media_id: Mapped[str | None] = mapped_column(Text)
    wa_message_id: Mapped[str | None] = mapped_column(Text, unique=True)
    is_draft: Mapped[bool] = mapped_column(Boolean, server_default="false")
    wa_status: Mapped[str | None] = mapped_column(Text)
    wa_error: Mapped[Any] = mapped_column(JSONB)
    local_file: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)  # bot | owner | system (outbound only)
    # inbound reply: what the quoted message was ("image:diyafa_rose_details", "text:…")
    reply_to: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class OwnerAlert(Base):
    __tablename__ = "owner_alerts"
    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.conversations.id", ondelete="CASCADE")
    )
    reason: Mapped[str] = mapped_column(Text)
    blocking: Mapped[bool] = mapped_column(Boolean)
    summary: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    status: Mapped[str] = mapped_column(Text, server_default="open")
    owner_note: Mapped[str | None] = mapped_column(Text)
    owner_reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    customer_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class ToolLog(Base):
    __tablename__ = "tool_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.conversations.id", ondelete="SET NULL")
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    tool: Mapped[str] = mapped_column(Text)
    input: Mapped[Any] = mapped_column(JSONB)
    output: Mapped[Any] = mapped_column(JSONB)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    tokens: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()


class ReplyFeedback(Base):
    __tablename__ = "reply_feedback"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.messages.id", ondelete="CASCADE")
    )
    rating: Mapped[int] = mapped_column(SmallInteger)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class BotHold(Base):
    __tablename__ = "bot_holds"
    hold_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bot.conversations.id", ondelete="CASCADE")
    )
    product_id: Mapped[str] = mapped_column(Text)
    booking_date: Mapped[date] = mapped_column(Date)
    slot: Mapped[str] = mapped_column(Text)
    hold_type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str | None] = mapped_column(Text, unique=True)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    nudge_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class OwnerRule(Base):
    __tablename__ = "owner_rules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(Text)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[str | None] = mapped_column(Text)
