"""add team_stage_assignments_json column to project_settings

Revision ID: d0f6a2b4c375
Revises: c9e5f1a3b264
Create Date: 2026-12-11 22:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d0f6a2b4c375"
down_revision: Union[str, None] = "c9e5f1a3b264"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "project_settings",
        sa.Column(
            "team_stage_assignments_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("project_settings", "team_stage_assignments_json")
