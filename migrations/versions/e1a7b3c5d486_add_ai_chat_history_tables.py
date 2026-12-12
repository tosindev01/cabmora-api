"""add ai_conversations and ai_messages tables for persistent per-user Claude chat history

Revision ID: e1a7b3c5d486
Revises: d0f6a2b4c375
Create Date: 2026-12-12 01:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1a7b3c5d486"
down_revision: Union[str, Sequence[str], None] = "d0f6a2b4c375"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "ai_conversations" not in existing:
        op.create_table(
            "ai_conversations",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=240), nullable=False, server_default="New conversation"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_ai_conversations_user_id", "ai_conversations", ["user_id"])
        op.create_index("ix_ai_conversations_created_at", "ai_conversations", ["created_at"])
        op.create_index("ix_ai_conversations_updated_at", "ai_conversations", ["updated_at"])

    if "ai_messages" not in existing:
        op.create_table(
            "ai_messages",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("conversation_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("sender", sa.String(length=16), nullable=False, server_default="user"),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_ai_messages_conversation_id", "ai_messages", ["conversation_id"])
        op.create_index("ix_ai_messages_user_id", "ai_messages", ["user_id"])
        op.create_index("ix_ai_messages_created_at", "ai_messages", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_ai_messages_created_at", table_name="ai_messages")
    op.drop_index("ix_ai_messages_user_id", table_name="ai_messages")
    op.drop_index("ix_ai_messages_conversation_id", table_name="ai_messages")
    op.drop_table("ai_messages")

    op.drop_index("ix_ai_conversations_updated_at", table_name="ai_conversations")
    op.drop_index("ix_ai_conversations_created_at", table_name="ai_conversations")
    op.drop_index("ix_ai_conversations_user_id", table_name="ai_conversations")
    op.drop_table("ai_conversations")
