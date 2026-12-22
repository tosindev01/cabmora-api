"""Add is_archived to community_posts and author_id to community_comments.

Revision ID: d8f2a4c6e910
Revises: c5e1f7a9b820
Create Date: 2026-12-22 22:59:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "d8f2a4c6e910"
down_revision = "c5e1f7a9b820"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    post_cols = {c["name"] for c in inspector.get_columns("community_posts")}
    if "is_archived" not in post_cols:
        op.add_column(
            "community_posts",
            sa.Column(
                "is_archived",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
        op.create_index("ix_community_posts_is_archived", "community_posts", ["is_archived"])

    comment_cols = {c["name"] for c in inspector.get_columns("community_comments")}
    if "author_id" not in comment_cols:
        op.add_column(
            "community_comments",
            sa.Column("author_id", sa.String(length=64), nullable=True),
        )
        op.create_index("ix_community_comments_author_id", "community_comments", ["author_id"])


def downgrade() -> None:
    op.drop_index("ix_community_comments_author_id", table_name="community_comments")
    op.drop_column("community_comments", "author_id")
    op.drop_index("ix_community_posts_is_archived", table_name="community_posts")
    op.drop_column("community_posts", "is_archived")
