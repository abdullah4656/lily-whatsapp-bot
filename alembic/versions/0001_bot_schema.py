"""bot schema: all bot-owned tables (spec §3.2, §14.4, §14.7, §14.8)

No foreign keys point at public.* on purpose:
- public.products.id is the Shopify handle and is renamed by the product sync
  (ON UPDATE CASCADE from bookings); a bot FK would block those renames.
- the admin panel deletes delivery_zones rows; a bot FK would block that.
A check (Phase 2) reports catalog / alias rows that point at missing public rows instead.

Revision ID: 0001
Revises:
Create Date: 2026-12-04
"""

from alembic import op
from app.sqlutil import split_sql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

ESCALATION_REASONS = (
    "under_24h",
    "period_full",
    "outside_window_time",
    "hostess_request",
    "tawziat_request",
    "add_to_existing_booking",
    "unknown_area",
    "stairs_check",
    "complaint",
    "delivery_issue",
    "gift_order",
    "other_policy",
    "technical",
    "booking_ready_for_payment",
    "payment_proof_received",
)
_reasons_sql = ", ".join(f"'{r}'" for r in ESCALATION_REASONS)

UPGRADE = f"""
create table bot.catalog (
    key                text primary key,
    product_id         text not null,              -- public.products.id (Shopify handle)
    name_ar            text not null,
    name_en            text not null,
    shopify_product_id text,
    shopify_variant_id text,
    floor_rule         text not null check (floor_rule in ('ground_only', 'wide_stairs')),
    auto_bookable      boolean not null default true,
    detail_media_id    text,
    required_fields    jsonb not null default '[]'::jsonb,
    rules              jsonb not null default '{{}}'::jsonb,
    sort_order         int not null default 0,
    updated_at         timestamptz not null default now()
);
create unique index uq_catalog_product_id on bot.catalog (product_id);

create table bot.catalog_addons (
    key                text primary key,
    applies_to         text[] not null,
    name_ar            text not null,
    name_en            text not null,
    shopify_variant_id text,
    max_qty            int,
    escalate           boolean not null default false,
    notes              text,
    updated_at         timestamptz not null default now()
);

create table bot.area_aliases (
    id               bigint generated always as identity primary key,
    delivery_zone_id uuid not null,                -- public.delivery_zones.id
    alias            text not null unique          -- normalised text
);
create index idx_area_aliases_zone on bot.area_aliases (delivery_zone_id);

create table bot.media (
    id                   text primary key,
    file_name            text not null,
    mime                 text not null,
    caption_ar           text,
    note                 text,
    wa_media_id          text,
    wa_media_uploaded_at timestamptz
);

create table bot.settings (
    key        text primary key,
    value      jsonb,
    updated_at timestamptz not null default now()
);

create table bot.conversations (
    id                     uuid primary key default gen_random_uuid(),
    phone                  text not null unique,   -- E.164
    customer_name          text,
    language               text not null default 'ar' check (language in ('ar', 'en')),
    mode                   text not null default 'bot' check (mode in ('bot', 'waiting_owner', 'human')),
    role                   text not null default 'customer' check (role in ('customer', 'gift_recipient')),
    linked_conversation_id uuid references bot.conversations (id) on delete set null,
    stage                  text not null default 'new',
    booking_draft          jsonb not null default '{{}}'::jsonb,
    active_hold_id         uuid,
    last_customer_msg_at   timestamptz,
    last_bot_msg_at        timestamptz,
    created_at             timestamptz not null default now(),
    updated_at             timestamptz not null default now()
);
create index idx_conversations_mode on bot.conversations (mode) where mode <> 'bot';

create table bot.messages (
    id              uuid primary key default gen_random_uuid(),
    conversation_id uuid not null references bot.conversations (id) on delete cascade,
    direction       text not null check (direction in ('in', 'out')),
    kind            text not null check (kind in ('text', 'image', 'audio', 'document', 'template', 'system')),
    text            text,
    media_id        text,
    wa_message_id   text unique,
    is_draft        boolean not null default false,
    created_at      timestamptz not null default now()
);
create index idx_messages_conversation on bot.messages (conversation_id, created_at);

create table bot.owner_alerts (
    id                   uuid primary key default gen_random_uuid(),
    conversation_id      uuid not null references bot.conversations (id) on delete cascade,
    reason               text not null check (reason in ({_reasons_sql})),
    blocking             boolean not null,
    summary              text not null,
    payload              jsonb not null default '{{}}'::jsonb,
    status               text not null default 'open' check (status in ('open', 'approved', 'rejected', 'resolved')),
    owner_note           text,
    owner_reminded_at    timestamptz,
    customer_notified_at timestamptz,
    resolved_by          text,
    resolved_at          timestamptz,
    created_at           timestamptz not null default now()
);
create index idx_owner_alerts_open on bot.owner_alerts (created_at) where status = 'open';
create index idx_owner_alerts_conversation on bot.owner_alerts (conversation_id);

create table bot.tool_logs (
    id              bigint generated always as identity primary key,
    conversation_id uuid references bot.conversations (id) on delete set null,
    turn_id         uuid,
    tool            text not null,
    input           jsonb,
    output          jsonb,
    duration_ms     int,
    tokens          jsonb,
    created_at      timestamptz not null default now()
);
create index idx_tool_logs_conversation on bot.tool_logs (conversation_id, created_at);
create index idx_tool_logs_created on bot.tool_logs (created_at);

create table bot.reply_feedback (
    id         bigint generated always as identity primary key,
    message_id uuid not null references bot.messages (id) on delete cascade,
    rating     smallint not null check (rating in (-1, 1)),
    note       text,
    created_by text,
    created_at timestamptz not null default now()
);

create table bot.bot_holds (
    hold_id          uuid primary key,             -- public.booking_holds.id
    conversation_id  uuid not null references bot.conversations (id) on delete cascade,
    product_id       text not null,
    booking_date     date not null,
    slot             text not null check (slot in ('morning', 'evening')),
    hold_type        text not null check (hold_type in ('soft', 'payment')),
    status           text not null default 'active' check (status in ('active', 'converted', 'expired', 'released')),
    expires_at       timestamptz not null,
    idempotency_key  text unique,
    reminder_sent_at timestamptz,
    nudge_sent_at    timestamptz,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);
create index idx_bot_holds_active on bot.bot_holds (expires_at) where status = 'active';

-- Runtime user: data access only, no DDL (spec §14.2). Skipped if the role does not exist yet.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'lily_bot') then
        grant usage on schema bot to lily_bot;
        grant select, insert, update, delete on all tables in schema bot to lily_bot;
        grant usage, select on all sequences in schema bot to lily_bot;
        revoke insert, update, delete on bot.alembic_version from lily_bot;
    end if;
end $$;
"""

DOWNGRADE = """
drop table if exists bot.bot_holds;
drop table if exists bot.reply_feedback;
drop table if exists bot.tool_logs;
drop table if exists bot.owner_alerts;
drop table if exists bot.messages;
drop table if exists bot.conversations;
drop table if exists bot.settings;
drop table if exists bot.media;
drop table if exists bot.area_aliases;
drop table if exists bot.catalog_addons;
drop table if exists bot.catalog;
"""


def upgrade() -> None:
    for statement in split_sql(UPGRADE):
        op.execute(statement)


def downgrade() -> None:
    for statement in split_sql(DOWNGRADE):
        op.execute(statement)
