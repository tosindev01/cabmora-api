"""purge legacy mock seed rows from community and studio team tables

Revision ID: b8d4e0f2a153
Revises: a7c3d9e1f042
Create Date: 2026-12-09 23:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b8d4e0f2a153"
down_revision: Union[str, None] = "a7c3d9e1f042"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            DELETE FROM community_comments
            WHERE id IN ('cm-100a', 'cm-100b', 'cm-100c', 'cm-1', 'cm-2', 'cm-3')
               OR post_id IN ('post-100', 'post-100b', 'post-101', 'post-102', 'post-103')
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM community_collaborations
            WHERE id IN ('col-1', 'col-2')
               OR post_id IN ('post-100', 'post-100b', 'post-101', 'post-102', 'post-103')
               OR target_creator_id IN ('creator-klemzy', 'creator-grace', 'creator-sarah', 'creator-marcus', 'creator-lucas')
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM community_auto_follows
            WHERE target_creator_id IN ('creator-klemzy', 'creator-grace', 'creator-sarah', 'creator-marcus', 'creator-lucas')
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM community_posts
            WHERE id IN ('post-100', 'post-100b', 'post-101', 'post-102', 'post-103')
               OR creator_id IN ('creator-klemzy', 'creator-grace', 'creator-sarah', 'creator-marcus', 'creator-lucas')
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM community_followers
            WHERE id IN ('fol-1', 'fol-2', 'fol-3', 'fol-4')
               OR creator_id IN ('creator-klemzy', 'creator-grace', 'creator-sarah', 'creator-marcus', 'creator-lucas')
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM studio_team_members
            WHERE id IN ('tm-1', 'tm-2', 'tm-3', 'tm-4')
            """
        )
    )


def downgrade() -> None:
    # Purged legacy demo seed rows are not restored on downgrade.
    pass
