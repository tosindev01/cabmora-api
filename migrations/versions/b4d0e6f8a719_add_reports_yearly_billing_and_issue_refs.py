"""add creator_expenses table, yearly billing_cycle column, and issue reference_number/category

Revision ID: b4d0e6f8a719
Revises: a3c9d5e7f608
Create Date: 2026-12-18 23:30:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b4d0e6f8a719"
down_revision: Union[str, Sequence[str], None] = "a3c9d5e7f608"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "creator_subscriptions",
        sa.Column("billing_cycle", sa.String(length=16), nullable=False, server_default="monthly"),
    )
    op.add_column(
        "issue_reports",
        sa.Column("reference_number", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "issue_reports",
        sa.Column("category", sa.String(length=64), nullable=False, server_default="General"),
    )
    op.create_index(
        "ix_issue_reports_reference_number",
        "issue_reports",
        ["reference_number"],
        unique=False,
    )

    op.create_table(
        "creator_expenses",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("creator_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=True),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="Production"),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="GBP"),
        sa.Column("expense_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_creator_expenses_creator_id", "creator_expenses", ["creator_id"], unique=False)
    op.create_index("ix_creator_expenses_expense_date", "creator_expenses", ["expense_date"], unique=False)


def downgrade() -> None:
    op.drop_table("creator_expenses")
    op.drop_index("ix_issue_reports_reference_number", table_name="issue_reports")
    op.drop_column("issue_reports", "category")
    op.drop_column("issue_reports", "reference_number")
    op.drop_column("creator_subscriptions", "billing_cycle")
