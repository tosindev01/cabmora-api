from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database import Base


class SubscriptionPlanModel(Base):
    """Centrally configurable Cabmora Flow monthly subscription tier (GBP)."""

    __tablename__ = "subscription_plans"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    tagline: Mapped[str] = mapped_column(String(240), default="")
    monthly_price_minor: Mapped[int] = mapped_column(Integer)  # GBP pence (e.g. 999 = £9.99)
    currency: Mapped[str] = mapped_column(String(10), default="GBP")
    storage_gb: Mapped[int] = mapped_column(Integer)
    included_staff_seats: Mapped[int] = mapped_column(Integer)  # Additional to owner
    extra_seat_price_minor: Mapped[int] = mapped_column(Integer)  # GBP pence / month
    features_json: Mapped[dict[str, bool]] = mapped_column(JSON, default=dict)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SubscriptionPromoSettingModel(Base):
    """Singleton central configuration for Free Trial and Founding Members launch offer."""

    __tablename__ = "subscription_promo_settings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    trial_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    trial_days: Mapped[int] = mapped_column(Integer, default=30)
    trial_card_required: Mapped[bool] = mapped_column(Boolean, default=False)
    trial_feature_tier: Mapped[str] = mapped_column(String(32), default="business")
    trial_reminder_days_json: Mapped[list[int]] = mapped_column(JSON, default=lambda: [7, 21, 27])
    founding_offer_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    founding_discount_percent: Mapped[int] = mapped_column(Integer, default=30)
    founding_duration_months: Mapped[int] = mapped_column(Integer, default=3)
    founding_max_customers: Mapped[int] = mapped_column(Integer, default=100)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CreatorSubscriptionModel(Base):
    """Per-creator monthly Cabmora Flow subscription state, add-on seats, trial, and recovery window."""

    __tablename__ = "creator_subscriptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    plan_code: Mapped[str] = mapped_column(String(32), default="starter", index=True)
    billing_cycle: Mapped[str] = mapped_column(String(16), default="monthly")  # monthly | yearly
    status: Mapped[str] = mapped_column(
        String(32), default="trialing", index=True
    )  # trialing | active | past_due | canceled
    extra_staff_seats: Mapped[int] = mapped_column(Integer, default=0)
    trial_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_method_brand: Mapped[str] = mapped_column(String(40), default="")
    payment_method_last4: Mapped[str] = mapped_column(String(8), default="")
    payment_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    grace_period_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    founding_member: Mapped[bool] = mapped_column(Boolean, default=False)
    founding_months_remaining: Mapped[int] = mapped_column(Integer, default=0)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SubscriptionBillingEventModel(Base):
    """Persistent GBP subscription payment, upgrade/downgrade, add-on seat, and failure ledger."""

    __tablename__ = "subscription_billing_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    subscription_id: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    amount_minor: Mapped[int] = mapped_column(Integer, default=0)
    discount_applied_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(10), default="GBP")
    status: Mapped[str] = mapped_column(String(24), default="paid")  # paid | failed | pending
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SubscriptionUsageEventModel(Base):
    """Usage telemetry for AI requests, calls/meetings, gallery activity, and security events."""

    __tablename__ = "subscription_usage_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    metric: Mapped[str] = mapped_column(
        String(40), index=True
    )  # ai_request | call_created | gallery_view | security_event
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    meta_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
