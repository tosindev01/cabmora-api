from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class SubscriptionFeatureMetaDto(BaseModel):
    key: str
    label: str
    category: str


class SubscriptionPlanDto(BaseModel):
    code: str
    name: str
    tagline: str
    monthly_price_minor: int
    yearly_price_minor: int = 0
    yearly_discount_percent: int = 20
    currency: str = "GBP"
    storage_gb: int
    included_staff_seats: int
    extra_seat_price_minor: int
    features: dict[str, bool]
    sort_order: int
    is_active: bool = True


class SubscriptionPromoSettingsDto(BaseModel):
    trial_enabled: bool = True
    trial_days: int = 30
    trial_card_required: bool = False
    trial_feature_tier: str = "business"
    trial_reminder_days: list[int] = Field(default_factory=lambda: [7, 21, 27])
    founding_offer_enabled: bool = True
    founding_discount_percent: int = 30
    founding_duration_months: int = 3
    founding_max_customers: int = 100
    founding_claimed_count: int = 0
    founding_spots_remaining: int = 100


class PublicSubscriptionCatalogResponse(BaseModel):
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    yearly_discount_percent: int = 20
    currency: str = "GBP"
    plans: list[SubscriptionPlanDto]
    feature_catalog: list[SubscriptionFeatureMetaDto]
    promo: SubscriptionPromoSettingsDto


class SubscriptionUsageDto(BaseModel):
    storage_bytes: int
    storage_gb_used: float
    storage_limit_gb: int
    storage_percent: float
    staff_seats_used: int
    included_staff_seats: int
    extra_staff_seats: int
    total_staff_seats: int
    ai_requests_30d: int
    calls_created_30d: int
    gallery_views_30d: int
    security_events_30d: int


class SubscriptionBillingEventDto(BaseModel):
    id: str
    event_type: str
    description: str
    amount_minor: int
    discount_applied_minor: int
    currency: str = "GBP"
    status: str
    created_at: datetime


class DowngradeBlockerDto(BaseModel):
    kind: Literal["storage", "staff_seats"]
    current: float
    allowed: float
    unit: str
    message: str
    needed_extra_seats: int | None = None
    extra_seat_price_minor: int | None = None


class CreatorSubscriptionDetailResponse(BaseModel):
    id: str
    user_id: str
    plan_code: str
    plan_name: str
    effective_plan_code: str
    effective_plan_name: str
    status: Literal["trialing", "active", "past_due", "canceled"]
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    yearly_discount_percent: int = 20
    currency: str = "GBP"
    monthly_base_minor: int
    extra_staff_seats: int
    extra_seat_price_minor: int
    monthly_total_minor: int
    discounted_monthly_total_minor: int
    founding_member: bool
    founding_months_remaining: int
    founding_eligible_now: bool
    founding_discount_percent: int
    trial_started_at: datetime | None = None
    trial_ends_at: datetime | None = None
    trial_days_remaining: int | None = None
    trial_day_number: int | None = None
    trial_reminder_due: int | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    canceled_at: datetime | None = None
    payment_method_brand: str = ""
    payment_method_last4: str = ""
    payment_failed_at: datetime | None = None
    grace_period_ends_at: datetime | None = None
    in_grace_period: bool = False
    grace_days_remaining: int | None = None
    is_restricted: bool = False
    restriction_reason: str | None = None
    features: dict[str, bool]
    usage: SubscriptionUsageDto
    plans: list[SubscriptionPlanDto]
    feature_catalog: list[SubscriptionFeatureMetaDto]
    promo: SubscriptionPromoSettingsDto
    billing_history: list[SubscriptionBillingEventDto]


class ChangePlanRequest(BaseModel):
    plan_code: Literal["starter", "professional", "business", "studio"]
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    auto_purchase_extra_seats: bool = False
    apply_founding_offer: bool = True


class ChangePlanResponse(BaseModel):
    changed: bool
    message: str
    downgrade_blockers: list[DowngradeBlockerDto] = Field(default_factory=list)
    subscription: CreatorSubscriptionDetailResponse


class SubscriptionCheckoutResponse(BaseModel):
    mode: Literal["stripe", "direct"]
    checkout_url: str | None = None
    session_id: str | None = None
    message: str
    downgrade_blockers: list[DowngradeBlockerDto] = Field(default_factory=list)
    subscription: CreatorSubscriptionDetailResponse | None = None


class BillingPortalResponse(BaseModel):
    url: str


class UpdateExtraSeatsRequest(BaseModel):
    extra_staff_seats: int = Field(ge=0, le=100)


class UpdatePaymentMethodRequest(BaseModel):
    brand: str = Field(min_length=2, max_length=40)
    last4: str = Field(min_length=4, max_length=4, pattern=r"^\d{4}$")


class CancelSubscriptionRequest(BaseModel):
    cancel_at_period_end: bool = True


# ── Admin Subscription Management Schemas ────────────────────────────────────


class AdminSubscriberRowDto(BaseModel):
    subscription_id: str
    user_id: str
    full_name: str
    email: str
    plan_code: str
    plan_name: str
    status: str
    extra_staff_seats: int
    monthly_total_minor: int
    founding_member: bool
    founding_months_remaining: int
    storage_gb_used: float
    storage_limit_gb: int
    staff_seats_used: int
    total_staff_seats: int
    ai_requests_30d: int
    calls_created_30d: int
    trial_ends_at: datetime | None = None
    grace_period_ends_at: datetime | None = None
    payment_failed_at: datetime | None = None
    updated_at: datetime


class AdminSubscriptionsOverviewResponse(BaseModel):
    total_subscribers: int
    active_paid_count: int
    trialing_count: int
    past_due_count: int
    canceled_count: int
    mrr_minor: int
    currency: str = "GBP"
    plans: list[SubscriptionPlanDto]
    feature_catalog: list[SubscriptionFeatureMetaDto]
    promo: SubscriptionPromoSettingsDto
    subscribers: list[AdminSubscriberRowDto]


class AdminUpdatePlanRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    tagline: str | None = Field(default=None, max_length=240)
    monthly_price_minor: int | None = Field(default=None, ge=0, le=1000000)
    storage_gb: int | None = Field(default=None, ge=1, le=100000)
    included_staff_seats: int | None = Field(default=None, ge=0, le=500)
    extra_seat_price_minor: int | None = Field(default=None, ge=0, le=100000)
    features: dict[str, bool] | None = None
    is_active: bool | None = None


class AdminUpdatePromoRequest(BaseModel):
    trial_enabled: bool | None = None
    trial_days: int | None = Field(default=None, ge=0, le=180)
    trial_card_required: bool | None = None
    trial_feature_tier: Literal["starter", "professional", "business", "studio"] | None = None
    trial_reminder_days: list[int] | None = None
    founding_offer_enabled: bool | None = None
    founding_discount_percent: int | None = Field(default=None, ge=0, le=90)
    founding_duration_months: int | None = Field(default=None, ge=1, le=24)
    founding_max_customers: int | None = Field(default=None, ge=1, le=100000)


class AdminUpdateSubscriberRequest(BaseModel):
    plan_code: Literal["starter", "professional", "business", "studio"] | None = None
    status: Literal["trialing", "active", "past_due", "canceled"] | None = None
    extra_staff_seats: int | None = Field(default=None, ge=0, le=100)
    extend_trial_days: int | None = Field(default=None, ge=1, le=180)
    trigger_payment_failure: bool = False
    recover_payment: bool = False
    grant_founding_offer: bool | None = None
