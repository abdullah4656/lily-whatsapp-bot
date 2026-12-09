"""whatsapp: message delivery status + all inbound message kinds

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04
"""

from alembic import op
from app.sqlutil import split_sql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE = """
alter table bot.messages drop constraint if exists messages_kind_check;
alter table bot.messages add constraint messages_kind_check check (kind in (
    'text', 'image', 'audio', 'document', 'video', 'sticker', 'location', 'contacts',
    'interactive', 'reaction', 'template', 'system', 'unsupported'));
alter table bot.messages add column wa_status text
    check (wa_status in ('accepted', 'sent', 'delivered', 'read', 'failed'));
alter table bot.messages add column wa_error jsonb;
alter table bot.messages add column local_file text;
create index idx_messages_pending_turn on bot.messages (conversation_id, created_at desc) where direction = 'in';
"""

DOWNGRADE = """
drop index if exists bot.idx_messages_pending_turn;
alter table bot.messages drop column if exists local_file;
alter table bot.messages drop column if exists wa_error;
alter table bot.messages drop column if exists wa_status;
alter table bot.messages drop constraint if exists messages_kind_check;
alter table bot.messages add constraint messages_kind_check
    check (kind in ('text', 'image', 'audio', 'document', 'template', 'system'));
"""


def upgrade() -> None:
    for statement in split_sql(UPGRADE):
        op.execute(statement)


def downgrade() -> None:
    for statement in split_sql(DOWNGRADE):
        op.execute(statement)
