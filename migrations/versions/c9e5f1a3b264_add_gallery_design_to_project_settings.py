"""add gallery_design_json column to project_settings

Revision ID: c9e5f1a3b264
Revises: b8d4e0f2a153
Create Date: 2026-12-10 00:35:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c9e5f1a3b264"
down_revision: Union[str, None] = "b8d4e0f2a153"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "project_settings",
        sa.Column("gallery_design_json", sa.Text(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("project_settings", "gallery_design_json")
