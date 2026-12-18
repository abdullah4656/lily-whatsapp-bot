"""messages.reply_to: what a customer's WhatsApp reply quotes (e.g. one of our package images)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-16
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table bot.messages add column reply_to text")


def downgrade() -> None:
    op.execute("alter table bot.messages drop column reply_to")
