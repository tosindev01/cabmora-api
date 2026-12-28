"""add creator collaborations workspace tables

Revision ID: e9a3b5d7f021
Revises: d8f2a4c6e910
Create Date: 2026-12-28 19:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e9a3b5d7f021"
down_revision: str | None = "d8f2a4c6e910"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "creator_collaborations" not in existing_tables:
        op.create_table(
            "creator_collaborations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("project_id", sa.String(64), nullable=True),
            sa.Column("lead_creator_id", sa.String(64), nullable=False),
            sa.Column("collaborator_id", sa.String(64), nullable=False),
            sa.Column("initiated_by_id", sa.String(64), nullable=False),
            sa.Column("title", sa.String(240), nullable=False),
            sa.Column("job_type", sa.String(120), nullable=False, server_default="Photography & Videography"),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("lead_role", sa.String(120), nullable=False, server_default="Lead Creator"),
            sa.Column("collaborator_role", sa.String(120), nullable=False, server_default="Second Shooter"),
            sa.Column("responsibilities_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("shoot_date", sa.String(64), nullable=False, server_default=""),
            sa.Column("shoot_time", sa.String(64), nullable=False, server_default=""),
            sa.Column("location", sa.String(240), nullable=False, server_default=""),
            sa.Column("cover_storage_key", sa.String(500), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="pending_request"),
            sa.Column("agreed_fee_minor", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("deposit_amount_minor", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("currency", sa.String(10), nullable=False, server_default="GBP"),
            sa.Column("payment_status", sa.String(32), nullable=False, server_default="unpaid"),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_creator_collaborations_project_id", "creator_collaborations", ["project_id"])
        op.create_index("ix_creator_collaborations_lead_creator_id", "creator_collaborations", ["lead_creator_id"])
        op.create_index("ix_creator_collaborations_collaborator_id", "creator_collaborations", ["collaborator_id"])
        op.create_index("ix_creator_collaborations_status", "creator_collaborations", ["status"])

    if "collaboration_messages" not in existing_tables:
        op.create_table(
            "collaboration_messages",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("collaboration_id", sa.String(64), nullable=False),
            sa.Column("sender_id", sa.String(64), nullable=False),
            sa.Column("sender_name", sa.String(200), nullable=False),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("attachment_storage_key", sa.String(500), nullable=True),
            sa.Column("attachment_filename", sa.String(260), nullable=True),
            sa.Column("read_by_lead", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("read_by_collaborator", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_collaboration_messages_collaboration_id", "collaboration_messages", ["collaboration_id"])
        op.create_index("ix_collaboration_messages_created_at", "collaboration_messages", ["created_at"])

    if "collaboration_files" not in existing_tables:
        op.create_table(
            "collaboration_files",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("collaboration_id", sa.String(64), nullable=False),
            sa.Column("project_id", sa.String(64), nullable=True),
            sa.Column("uploader_id", sa.String(64), nullable=False),
            sa.Column("uploader_name", sa.String(200), nullable=False),
            sa.Column("uploader_role", sa.String(32), nullable=False, server_default="collaborator"),
            sa.Column("filename", sa.String(260), nullable=False),
            sa.Column("content_type", sa.String(120), nullable=False, server_default="application/octet-stream"),
            sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("storage_key", sa.String(500), nullable=False),
            sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
            sa.Column("assigned_category", sa.String(120), nullable=False, server_default="Deliverables"),
            sa.Column("approval_status", sa.String(32), nullable=False, server_default="pending_review"),
            sa.Column("review_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("reviewed_by_id", sa.String(64), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("released_to_client", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("released_asset_id", sa.String(64), nullable=True),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_collaboration_files_collaboration_id", "collaboration_files", ["collaboration_id"])
        op.create_index("ix_collaboration_files_project_id", "collaboration_files", ["project_id"])
        op.create_index("ix_collaboration_files_approval_status", "collaboration_files", ["approval_status"])

    if "collaboration_payments" not in existing_tables:
        op.create_table(
            "collaboration_payments",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("collaboration_id", sa.String(64), nullable=False),
            sa.Column("payer_id", sa.String(64), nullable=False),
            sa.Column("payee_id", sa.String(64), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False, server_default="deposit"),
            sa.Column("amount_minor", sa.Integer(), nullable=False),
            sa.Column("currency", sa.String(10), nullable=False, server_default="GBP"),
            sa.Column("method", sa.String(40), nullable=False, server_default="bank_transfer"),
            sa.Column("status", sa.String(32), nullable=False, server_default="recorded"),
            sa.Column("reference", sa.String(160), nullable=False, server_default=""),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("recorded_by_id", sa.String(64), nullable=False),
            sa.Column("accepted_by_id", sa.String(64), nullable=True),
            sa.Column("expense_id", sa.String(64), nullable=True),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_collaboration_payments_collaboration_id", "collaboration_payments", ["collaboration_id"])
        op.create_index("ix_collaboration_payments_payer_id", "collaboration_payments", ["payer_id"])
        op.create_index("ix_collaboration_payments_payee_id", "collaboration_payments", ["payee_id"])

    if "collaboration_activities" not in existing_tables:
        op.create_table(
            "collaboration_activities",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("collaboration_id", sa.String(64), nullable=False),
            sa.Column("actor_id", sa.String(64), nullable=False),
            sa.Column("actor_name", sa.String(200), nullable=False),
            sa.Column("kind", sa.String(48), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_collaboration_activities_collaboration_id", "collaboration_activities", ["collaboration_id"])


def downgrade() -> None:
    op.drop_table("collaboration_activities")
    op.drop_table("collaboration_payments")
    op.drop_table("collaboration_files")
    op.drop_table("collaboration_messages")
    op.drop_table("creator_collaborations")
