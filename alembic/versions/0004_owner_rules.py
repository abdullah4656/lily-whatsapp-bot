"""temporary owner rules (switches + notes)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07
"""

from alembic import op
from app.sqlutil import split_sql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UPGRADE = """
create table bot.owner_rules (
    id           uuid primary key default gen_random_uuid(),
    kind         text not null check (kind in ('pause_bot', 'pause_deema', 'pause_package', 'close_dates', 'note')),
    value        jsonb not null default '{}'::jsonb,
    created_by   text not null,
    created_at   timestamptz not null default now(),
    ends_at      timestamptz,
    cancelled_at timestamptz,
    cancelled_by text
);
create index idx_owner_rules_open on bot.owner_rules (created_at) where cancelled_at is null;
"""

DOWNGRADE = """
drop table if exists bot.owner_rules;
"""


def upgrade() -> None:
    for statement in split_sql(UPGRADE):
        op.execute(statement)


def downgrade() -> None:
    for statement in split_sql(DOWNGRADE):
        op.execute(statement)
