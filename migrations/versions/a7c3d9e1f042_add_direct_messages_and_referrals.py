"""add direct_messages and creator_referrals tables

Revision ID: a7c3d9e1f042
Revises: 9e4b2c7a1f31
Create Date: 2026-12-09 00:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7c3d9e1f042"
down_revision: Union[str, None] = "9e4b2c7a1f31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "direct_messages",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("project_title", sa.String(length=240), nullable=False, server_default=""),
        sa.Column("customer_id", sa.String(length=64), nullable=True),
        sa.Column("customer_name", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("customer_email", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("sender_id", sa.String(length=64), nullable=False),
        sa.Column("sender_role", sa.String(length=32), nullable=False, server_default="customer"),
        sa.Column("sender_name", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("attachment_url", sa.String(length=500), nullable=True),
        sa.Column("read_by_creator", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("read_by_customer", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_direct_messages_project_id", "direct_messages", ["project_id"])
    op.create_index("ix_direct_messages_customer_id", "direct_messages", ["customer_id"])
    op.create_index("ix_direct_messages_sender_id", "direct_messages", ["sender_id"])
    op.create_index("ix_direct_messages_created_at", "direct_messages", ["created_at"])

    op.create_table(
        "creator_referrals",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("creator_id", sa.String(length=64), nullable=False),
        sa.Column("referred_name", sa.String(length=200), nullable=False),
        sa.Column("referred_email", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="creator"),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="Invited"),
        sa.Column("reward_amount", sa.Integer(), nullable=False, server_default="350"),
        sa.Column("bonus_storage_gb", sa.Integer(), nullable=False, server_default="250"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_creator_referrals_creator_id", "creator_referrals", ["creator_id"])
    op.create_index("ix_creator_referrals_created_at", "creator_referrals", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_creator_referrals_created_at", table_name="creator_referrals")
    op.drop_index("ix_creator_referrals_creator_id", table_name="creator_referrals")
    op.drop_table("creator_referrals")

    op.drop_index("ix_direct_messages_created_at", table_name="direct_messages")
    op.drop_index("ix_direct_messages_sender_id", table_name="direct_messages")
    op.drop_index("ix_direct_messages_customer_id", table_name="direct_messages")
    op.drop_index("ix_direct_messages_project_id", table_name="direct_messages")
    op.drop_table("direct_messages")
