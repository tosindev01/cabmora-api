"""add message_auto_reply_settings table for creator AI auto-reply toggle

Revision ID: f2b8c4d6e597
Revises: e1a7b3c5d486
Create Date: 2026-12-12 02:25:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2b8c4d6e597"
down_revision: Union[str, Sequence[str], None] = "e1a7b3c5d486"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "message_auto_reply_settings" not in existing:
        op.create_table(
            "message_auto_reply_settings",
            sa.Column("user_id", sa.String(length=64), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("message_auto_reply_settings")
