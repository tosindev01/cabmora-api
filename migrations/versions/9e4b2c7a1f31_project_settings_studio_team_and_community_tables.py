"""project settings, studio team, and community persistence tables

Revision ID: 9e4b2c7a1f31
Revises: 4c1fabbff8bc
Create Date: 2026-12-08 18:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9e4b2c7a1f31'
down_revision: Union[str, Sequence[str], None] = '4c1fabbff8bc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create tables for studio team management, per-project settings, and community."""
    op.create_table(
        'studio_team_members',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('owner_id', sa.String(length=64), nullable=True),
        sa.Column('first_name', sa.String(length=120), nullable=False),
        sa.Column('last_name', sa.String(length=120), nullable=False),
        sa.Column('full_name', sa.String(length=240), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('joined', sa.String(length=64), nullable=False),
        sa.Column('avatar_url', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('studio_team_members', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_studio_team_members_email'), ['email'], unique=False)
        batch_op.create_index(batch_op.f('ix_studio_team_members_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_studio_team_members_role'), ['role'], unique=False)
        batch_op.create_index(batch_op.f('ix_studio_team_members_status'), ['status'], unique=False)

    op.create_table(
        'project_settings',
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('privacy_level', sa.String(length=64), nullable=False),
        sa.Column('access_password', sa.String(length=120), nullable=False),
        sa.Column('expiration_date', sa.String(length=64), nullable=False),
        sa.Column('disable_screenshots', sa.Boolean(), nullable=False),
        sa.Column('enable_watermarks', sa.Boolean(), nullable=False),
        sa.Column('allow_downloads', sa.Boolean(), nullable=False),
        sa.Column('download_quality', sa.String(length=64), nullable=False),
        sa.Column('pin_protected', sa.Boolean(), nullable=False),
        sa.Column('pin_code', sa.String(length=32), nullable=False),
        sa.Column('allow_commenting', sa.Boolean(), nullable=False),
        sa.Column('allow_proofing_notes', sa.Boolean(), nullable=False),
        sa.Column('require_client_auth', sa.Boolean(), nullable=False),
        sa.Column('allow_sharing', sa.Boolean(), nullable=False),
        sa.Column('allow_guest_reshare', sa.Boolean(), nullable=False),
        sa.Column('show_social_share', sa.Boolean(), nullable=False),
        sa.Column('assigned_team_member_ids_json', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('project_id'),
    )

    op.create_table(
        'community_posts',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('project_id', sa.String(length=64), nullable=False),
        sa.Column('project_title', sa.String(length=240), nullable=False),
        sa.Column('project_type', sa.String(length=80), nullable=False),
        sa.Column('client_name', sa.String(length=200), nullable=False),
        sa.Column('location', sa.String(length=200), nullable=False),
        sa.Column('venue_distance_km', sa.Float(), nullable=False),
        sa.Column('completed_date', sa.String(length=120), nullable=False),
        sa.Column('deliverables_summary', sa.String(length=300), nullable=False),
        sa.Column('creator_id', sa.String(length=64), nullable=False),
        sa.Column('creator_name', sa.String(length=200), nullable=False),
        sa.Column('creator_handle', sa.String(length=120), nullable=False),
        sa.Column('creator_specialization', sa.String(length=240), nullable=False),
        sa.Column('creator_avatar', sa.String(length=500), nullable=False),
        sa.Column('caption', sa.Text(), nullable=False),
        sa.Column('media_urls_json', sa.Text(), nullable=False),
        sa.Column('likes_count', sa.Integer(), nullable=False),
        sa.Column('liked_by_me', sa.Boolean(), nullable=False),
        sa.Column('created_at_label', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('community_posts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_community_posts_creator_id'), ['creator_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_community_posts_project_id'), ['project_id'], unique=False)

    op.create_table(
        'community_comments',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('post_id', sa.String(length=64), nullable=False),
        sa.Column('author_name', sa.String(length=200), nullable=False),
        sa.Column('author_role', sa.String(length=32), nullable=False),
        sa.Column('author_avatar', sa.String(length=500), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('created_at_label', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('community_comments', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_community_comments_post_id'), ['post_id'], unique=False)

    op.create_table(
        'community_followers',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('creator_id', sa.String(length=64), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('handle', sa.String(length=120), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.Column('specialization', sa.String(length=240), nullable=False),
        sa.Column('avatar', sa.String(length=500), nullable=False),
        sa.Column('followed_at', sa.String(length=64), nullable=False),
        sa.Column('auto_followed_via_like', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('community_followers', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_community_followers_creator_id'), ['creator_id'], unique=False)

    op.create_table(
        'community_auto_follows',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('follower_user_id', sa.String(length=64), nullable=False),
        sa.Column('target_creator_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('community_auto_follows', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_community_auto_follows_follower_user_id'), ['follower_user_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_community_auto_follows_target_creator_id'), ['target_creator_id'], unique=False)

    op.create_table(
        'community_collaborations',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('post_id', sa.String(length=64), nullable=False),
        sa.Column('project_title', sa.String(length=240), nullable=False),
        sa.Column('requester_name', sa.String(length=200), nullable=False),
        sa.Column('requester_role', sa.String(length=32), nullable=False),
        sa.Column('requester_avatar', sa.String(length=500), nullable=False),
        sa.Column('target_creator_id', sa.String(length=64), nullable=False),
        sa.Column('target_creator_name', sa.String(length=200), nullable=False),
        sa.Column('proposed_role', sa.String(length=200), nullable=False),
        sa.Column('proposed_date', sa.String(length=100), nullable=False),
        sa.Column('budget_or_split', sa.String(length=140), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('direction', sa.String(length=32), nullable=False),
        sa.Column('created_at_label', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('community_collaborations', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_community_collaborations_post_id'), ['post_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_community_collaborations_status'), ['status'], unique=False)
        batch_op.create_index(batch_op.f('ix_community_collaborations_target_creator_id'), ['target_creator_id'], unique=False)


def downgrade() -> None:
    """Drop tables for studio team management, per-project settings, and community."""
    op.drop_table('community_collaborations')
    op.drop_table('community_auto_follows')
    op.drop_table('community_followers')
    op.drop_table('community_comments')
    op.drop_table('community_posts')
    op.drop_table('project_settings')
    op.drop_table('studio_team_members')
