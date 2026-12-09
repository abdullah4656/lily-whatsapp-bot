"""owner side: who wrote an outbound message, owner WhatsApp notification time, drafts index

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04
"""

from alembic import op
from app.sqlutil import split_sql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = """
alter table bot.messages add column author text check (author in ('bot', 'owner', 'system'));
update bot.messages set author = 'bot' where direction = 'out' and author is null;
alter table bot.owner_alerts add column owner_notified_at timestamptz;
create index idx_messages_drafts on bot.messages (created_at) where is_draft;
"""

DOWNGRADE = """
drop index if exists bot.idx_messages_drafts;
alter table bot.owner_alerts drop column if exists owner_notified_at;
alter table bot.messages drop column if exists author;
"""


def upgrade() -> None:
    for statement in split_sql(UPGRADE):
        op.execute(statement)


def downgrade() -> None:
    for statement in split_sql(DOWNGRADE):
        op.execute(statement)
