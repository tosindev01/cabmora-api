"""add cabmora flow subscription plans, entitlements, and usage tables

Revision ID: a3c9d5e7f608
Revises: f2b8c4d6e597
Create Date: 2026-12-14 01:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3c9d5e7f608"
down_revision: Union[str, Sequence[str], None] = "f2b8c4d6e597"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "subscription_plans",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("tagline", sa.String(length=240), nullable=False, server_default=""),
        sa.Column("monthly_price_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="GBP"),
        sa.Column("storage_gb", sa.Integer(), nullable=False),
        sa.Column("included_staff_seats", sa.Integer(), nullable=False),
        sa.Column("extra_seat_price_minor", sa.Integer(), nullable=False),
        sa.Column("features_json", sa.JSON(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("code"),
    )

    op.create_table(
        "subscription_promo_settings",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("trial_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("trial_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("trial_card_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("trial_feature_tier", sa.String(length=32), nullable=False, server_default="business"),
        sa.Column("trial_reminder_days_json", sa.JSON(), nullable=False),
        sa.Column("founding_offer_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("founding_discount_percent", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("founding_duration_months", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("founding_max_customers", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "creator_subscriptions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("plan_code", sa.String(length=32), nullable=False, server_default="starter"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="trialing"),
        sa.Column("extra_staff_seats", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trial_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payment_method_brand", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("payment_method_last4", sa.String(length=8), nullable=False, server_default=""),
        sa.Column("payment_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_period_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("founding_member", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("founding_months_remaining", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stripe_customer_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_subscription_id", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_creator_subscriptions_user_id", "creator_subscriptions", ["user_id"], unique=True)
    op.create_index("ix_creator_subscriptions_plan_code", "creator_subscriptions", ["plan_code"], unique=False)
    op.create_index("ix_creator_subscriptions_status", "creator_subscriptions", ["status"], unique=False)

    op.create_table(
        "subscription_billing_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("subscription_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("amount_minor", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("discount_applied_minor", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="GBP"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="paid"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_subscription_billing_events_user_id", "subscription_billing_events", ["user_id"], unique=False)
    op.create_index("ix_subscription_billing_events_subscription_id", "subscription_billing_events", ["subscription_id"], unique=False)
    op.create_index("ix_subscription_billing_events_event_type", "subscription_billing_events", ["event_type"], unique=False)
    op.create_index("ix_subscription_billing_events_created_at", "subscription_billing_events", ["created_at"], unique=False)

    op.create_table(
        "subscription_usage_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("metric", sa.String(length=40), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("meta_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_subscription_usage_events_user_id", "subscription_usage_events", ["user_id"], unique=False)
    op.create_index("ix_subscription_usage_events_metric", "subscription_usage_events", ["metric"], unique=False)
    op.create_index("ix_subscription_usage_events_created_at", "subscription_usage_events", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_table("subscription_usage_events")
    op.drop_table("subscription_billing_events")
    op.drop_table("creator_subscriptions")
    op.drop_table("subscription_promo_settings")
    op.drop_table("subscription_plans")
