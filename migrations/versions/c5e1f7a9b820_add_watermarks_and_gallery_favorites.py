"""add creator watermark settings and gallery favorites tables

Revision ID: c5e1f7a9b820
Revises: b4d0e6f8a719
Create Date: 2026-12-20 10:35:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c5e1f7a9b820"
down_revision: Union[str, Sequence[str], None] = "b4d0e6f8a719"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "creator_watermark_settings",
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )

    op.create_table(
        "gallery_favorites",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("asset_id", sa.String(length=64), nullable=False),
        sa.Column("actor_key", sa.String(length=120), nullable=False),
        sa.Column("actor_name", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "asset_id",
            "actor_key",
            name="uq_gallery_fav_project_asset_actor",
        ),
    )
    op.create_index("ix_gallery_favorites_project_id", "gallery_favorites", ["project_id"])
    op.create_index("ix_gallery_favorites_asset_id", "gallery_favorites", ["asset_id"])
    op.create_index("ix_gallery_favorites_actor_key", "gallery_favorites", ["actor_key"])
    op.create_index("ix_gallery_favorites_created_at", "gallery_favorites", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_gallery_favorites_created_at", table_name="gallery_favorites")
    op.drop_index("ix_gallery_favorites_actor_key", table_name="gallery_favorites")
    op.drop_index("ix_gallery_favorites_asset_id", table_name="gallery_favorites")
    op.drop_index("ix_gallery_favorites_project_id", table_name="gallery_favorites")
    op.drop_table("gallery_favorites")
    op.drop_table("creator_watermark_settings")
