"""bot.reply_examples: Lily's real replies used as style examples (RAG)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table bot.reply_examples (
            id            uuid primary key default gen_random_uuid(),
            customer_text text not null,
            reply_text    text not null,
            source        text not null check (source in ('chat_export', 'owner_edit')),
            embedding     double precision[] not null,
            active        boolean not null default true,
            created_at    timestamptz not null default now(),
            unique (customer_text, reply_text)
        )
    """)
    op.execute("""
        do $$
        begin
            if exists (select 1 from pg_roles where rolname = 'lily_bot') then
                grant select, insert, update, delete on bot.reply_examples to lily_bot;
            end if;
        end $$
    """)


def downgrade() -> None:
    op.execute("drop table bot.reply_examples")
