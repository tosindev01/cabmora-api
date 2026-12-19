"""Central Cabmora Flow subscription plan catalog, entitlement resolution, and usage enforcement.

Source of truth matching CABMORA FLOW — FINAL SUBSCRIPTION SUMMARY & DEVELOPER SPECIFICATION v1.0:
- Monthly GBP (£) plans ONLY (no annual billing):
  * Starter:      £9.99/mo  | 10 GB  | 1 additional staff seat (+ owner) | Extra seat £4.99/mo
  * Professional: £14.99/mo | 50 GB  | 2 additional staff seats (+ owner) | Extra seat £4.99/mo
  * Business:     £19.99/mo | 200 GB | 5 additional staff seats (+ owner) | Extra seat £5.99/mo
  * Studio:       £24.99/mo | 500 GB | 10 additional staff seats (+ owner) | Extra seat £6.99/mo
- Free Trial: 30 days, no card required, Business-level access, reminders on days 7, 21, 27.
- Founding Members Offer: 30% off first 3 paid months for the first 100 paying customers.
- Payment Failure Recovery: 7-day grace window before restrictions apply.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.entities.user import UserRole
from app.infrastructure.models.asset import AssetModel, StoredObjectModel
from app.infrastructure.models.collaboration import StudioTeamMemberModel
from app.infrastructure.models.project import ProjectModel
from app.infrastructure.models.subscription import (
    CreatorSubscriptionModel,
    SubscriptionBillingEventModel,
    SubscriptionPlanModel,
    SubscriptionPromoSettingModel,
    SubscriptionUsageEventModel,
)

# Ordered catalog of all 25 features from Pages 1–2 of the specification.
FEATURE_CATALOG: list[dict[str, str]] = [
    {"key": "business_dashboard", "label": "Business dashboard", "category": "Core Workspace"},
    {"key": "client_management", "label": "Client management", "category": "Core Workspace"},
    {"key": "booking_management", "label": "Booking management", "category": "Core Workspace"},
    {"key": "payment_management", "label": "Payment management", "category": "Billing & Finance"},
    {"key": "invoice_generation", "label": "Invoice generation", "category": "Billing & Finance"},
    {"key": "project_management", "label": "Project management", "category": "Projects & Delivery"},
    {"key": "work_progress_tracking", "label": "Work progress tracking", "category": "Projects & Delivery"},
    {"key": "active_projects", "label": "Active projects", "category": "Projects & Delivery"},
    {"key": "client_messaging", "label": "Client messaging", "category": "Cabmora Connect"},
    {"key": "client_photo_galleries", "label": "Client photo galleries", "category": "Cabmora Secure Gallery"},
    {"key": "watermark_protection", "label": "Watermark protection", "category": "Cabmora Secure Gallery"},
    {"key": "screenshot_prevention", "label": "Screenshot prevention", "category": "Cabmora Secure Gallery"},
    {"key": "advanced_gallery_security", "label": "Advanced gallery security", "category": "Cabmora Secure Gallery"},
    {"key": "ai_assistant", "label": "AI assistant", "category": "Intelligence & Automation"},
    {"key": "customisable_business_website", "label": "Customisable business website", "category": "Website & Bookings"},
    {"key": "website_booking_integration", "label": "Website booking integration", "category": "Website & Bookings"},
    {"key": "voice_and_video_calls", "label": "Voice and video calls", "category": "Cabmora Connect"},
    {"key": "client_meeting_rooms", "label": "Client meeting rooms", "category": "Cabmora Connect"},
    {"key": "staff_management", "label": "Staff management", "category": "Team & Operations"},
    {"key": "advanced_staff_permissions", "label": "Advanced staff permissions", "category": "Team & Operations"},
    {"key": "business_analytics", "label": "Business analytics", "category": "Intelligence & Automation"},
    {"key": "customised_business_workflows", "label": "Customised business workflows", "category": "Team & Operations"},
    {"key": "advanced_administration", "label": "Advanced administration", "category": "Enterprise & Support"},
    {"key": "priority_support", "label": "Priority support", "category": "Enterprise & Support"},
    {"key": "cabmora_community", "label": "Cabmora Community", "category": "Network & Growth"},
]

FEATURE_LABELS: dict[str, str] = {item["key"]: item["label"] for item in FEATURE_CATALOG}

_ALL_PLANS_FEATURES = {
    "business_dashboard",
    "client_management",
    "booking_management",
    "payment_management",
    "invoice_generation",
    "project_management",
    "work_progress_tracking",
    "active_projects",
    "client_messaging",
    "client_photo_galleries",
    "watermark_protection",
    "staff_management",
    "cabmora_community",
}

_PRO_AND_ABOVE_FEATURES = _ALL_PLANS_FEATURES | {
    "screenshot_prevention",
    "ai_assistant",
    "customisable_business_website",
    "website_booking_integration",
    "voice_and_video_calls",
    "client_meeting_rooms",
}

_BUSINESS_AND_ABOVE_FEATURES = _PRO_AND_ABOVE_FEATURES | {
    "advanced_gallery_security",
    "advanced_staff_permissions",
    "business_analytics",
    "customised_business_workflows",
}

_STUDIO_FEATURES = _BUSINESS_AND_ABOVE_FEATURES | {
    "advanced_administration",
    "priority_support",
}


def _build_feature_map(enabled: set[str]) -> dict[str, bool]:
    return {item["key"]: (item["key"] in enabled) for item in FEATURE_CATALOG}


DEFAULT_PLANS: list[dict[str, Any]] = [
    {
        "code": "starter",
        "name": "Starter",
        "tagline": "Essential tools for solo creatives launching their Cabmora Flow studio.",
        "monthly_price_minor": 999,
        "currency": "GBP",
        "storage_gb": 10,
        "included_staff_seats": 1,
        "extra_seat_price_minor": 499,
        "features_json": _build_feature_map(_ALL_PLANS_FEATURES),
        "sort_order": 1,
    },
    {
        "code": "professional",
        "name": "Professional",
        "tagline": "AI assistant, customisable studio website, calls, and screenshot prevention.",
        "monthly_price_minor": 1499,
        "currency": "GBP",
        "storage_gb": 50,
        "included_staff_seats": 2,
        "extra_seat_price_minor": 499,
        "features_json": _build_feature_map(_PRO_AND_ABOVE_FEATURES),
        "sort_order": 2,
    },
    {
        "code": "business",
        "name": "Business",
        "tagline": "Advanced gallery security, analytics, staff permissions, and custom workflows.",
        "monthly_price_minor": 1999,
        "currency": "GBP",
        "storage_gb": 200,
        "included_staff_seats": 5,
        "extra_seat_price_minor": 599,
        "features_json": _build_feature_map(_BUSINESS_AND_ABOVE_FEATURES),
        "sort_order": 3,
    },
    {
        "code": "studio",
        "name": "Studio",
        "tagline": "Maximum 500GB vault, 10 included staff seats, advanced administration & priority support.",
        "monthly_price_minor": 2499,
        "currency": "GBP",
        "storage_gb": 500,
        "included_staff_seats": 10,
        "extra_seat_price_minor": 699,
        "features_json": _build_feature_map(_STUDIO_FEATURES),
        "sort_order": 4,
    },
]

FEATURE_MIN_PLAN_NAME: dict[str, str] = {
    "screenshot_prevention": "Professional (£14.99/mo)",
    "ai_assistant": "Professional (£14.99/mo)",
    "customisable_business_website": "Professional (£14.99/mo)",
    "website_booking_integration": "Professional (£14.99/mo)",
    "voice_and_video_calls": "Professional (£14.99/mo)",
    "client_meeting_rooms": "Professional (£14.99/mo)",
    "advanced_gallery_security": "Business (£19.99/mo)",
    "advanced_staff_permissions": "Business (£19.99/mo)",
    "business_analytics": "Business (£19.99/mo)",
    "customised_business_workflows": "Business (£19.99/mo)",
    "advanced_administration": "Studio (£24.99/mo)",
    "priority_support": "Studio (£24.99/mo)",
}

BYTES_PER_GB = 1024 * 1024 * 1024
PAYMENT_FAILURE_GRACE_DAYS = 7


async def ensure_subscription_catalog(session: AsyncSession) -> tuple[list[SubscriptionPlanModel], SubscriptionPromoSettingModel]:
    """Ensure the 4 GBP monthly plans and singleton trial/promo settings exist in PostgreSQL."""
    now = datetime.now(timezone.utc)
    existing_plans = list(
        await session.scalars(
            select(SubscriptionPlanModel).order_by(SubscriptionPlanModel.sort_order.asc())
        )
    )
    existing_codes = {p.code for p in existing_plans}
    dirty = False
    for spec in DEFAULT_PLANS:
        if spec["code"] not in existing_codes:
            session.add(SubscriptionPlanModel(**spec, is_active=True, updated_at=now))
            dirty = True

    promo = await session.get(SubscriptionPromoSettingModel, "default")
    if promo is None:
        promo = SubscriptionPromoSettingModel(
            id="default",
            trial_enabled=True,
            trial_days=30,
            trial_card_required=False,
            trial_feature_tier="business",
            trial_reminder_days_json=[7, 21, 27],
            founding_offer_enabled=True,
            founding_discount_percent=30,
            founding_duration_months=3,
            founding_max_customers=100,
            updated_at=now,
        )
        session.add(promo)
        dirty = True

    if dirty:
        await session.commit()
        existing_plans = list(
            await session.scalars(
                select(SubscriptionPlanModel).order_by(SubscriptionPlanModel.sort_order.asc())
            )
        )
        promo = await session.get(SubscriptionPromoSettingModel, "default")

    assert promo is not None
    return existing_plans, promo


async def get_or_create_creator_subscription(
    session: AsyncSession,
    user_id: str,
    *,
    preferred_plan_code: str | None = None,
    billing_cycle: str = "monthly",
) -> CreatorSubscriptionModel:
    """Return a creator's subscription row, starting a 30-day Free Trial on their chosen plan if new."""
    plans, promo = await ensure_subscription_catalog(session)
    sub = await session.scalar(
        select(CreatorSubscriptionModel).where(CreatorSubscriptionModel.user_id == user_id)
    )
    if sub is not None:
        return sub

    now = datetime.now(timezone.utc)
    valid_codes = {p.code for p in plans}
    normalized_cycle = "yearly" if billing_cycle == "yearly" else "monthly"
    chosen_code = (
        preferred_plan_code
        if preferred_plan_code and preferred_plan_code in valid_codes
        else None
    )

    if promo.trial_enabled and promo.trial_days > 0:
        trial_tier = (
            chosen_code
            or (promo.trial_feature_tier if promo.trial_feature_tier in valid_codes else "business")
        )
        sub = CreatorSubscriptionModel(
            id=f"sub-{uuid4().hex[:12]}",
            user_id=user_id,
            plan_code=trial_tier,
            status="trialing",
            billing_cycle=normalized_cycle,
            extra_staff_seats=0,
            trial_started_at=now,
            trial_ends_at=now + timedelta(days=promo.trial_days),
            current_period_start=now,
            current_period_end=now + timedelta(days=promo.trial_days),
            cancel_at_period_end=False,
            created_at=now,
            updated_at=now,
        )
        session.add(sub)
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=user_id,
                subscription_id=sub.id,
                event_type="trial_started",
                description=f"Started {promo.trial_days}-day Free Trial ({trial_tier.title()} {normalized_cycle} plan, no card required)",
                amount_minor=0,
                discount_applied_minor=0,
                currency="GBP",
                status="paid",
                created_at=now,
            )
        )
    else:
        starter_tier = chosen_code or "starter"
        period_days = 365 if normalized_cycle == "yearly" else 30
        sub = CreatorSubscriptionModel(
            id=f"sub-{uuid4().hex[:12]}",
            user_id=user_id,
            plan_code=starter_tier,
            status="active",
            billing_cycle=normalized_cycle,
            extra_staff_seats=0,
            current_period_start=now,
            current_period_end=now + timedelta(days=period_days),
            cancel_at_period_end=False,
            created_at=now,
            updated_at=now,
        )
        session.add(sub)

    await session.commit()
    await session.refresh(sub)
    return sub


@dataclass
class LiveUsageSnapshot:
    storage_bytes: int
    storage_gb_used: float
    staff_seats_used: int
    ai_requests_30d: int
    calls_created_30d: int
    gallery_views_30d: int
    security_events_30d: int


async def compute_creator_usage(session: AsyncSession, user_id: str) -> LiveUsageSnapshot:
    """Compute real-time storage, internal staff seats (excluding clients), and 30-day activity."""
    # Storage: sum byte_size of unique StoredObject blobs referenced by original assets in this creator's projects.
    project_ids = list(
        await session.scalars(select(ProjectModel.id).where(ProjectModel.creator_id == user_id))
    )
    storage_bytes = 0
    if project_ids:
        distinct_hashes = list(
            await session.scalars(
                select(AssetModel.content_hash)
                .where(AssetModel.project_id.in_(project_ids))
                .distinct()
            )
        )
        if distinct_hashes:
            total = await session.scalar(
                select(func.coalesce(func.sum(StoredObjectModel.byte_size), 0)).where(
                    StoredObjectModel.content_hash.in_(distinct_hashes)
                )
            )
            storage_bytes = int(total or 0)

    # Internal staff seats ONLY: owner is never counted; client accounts & suspended staff never count.
    staff_count = await session.scalar(
        select(func.count(StudioTeamMemberModel.id)).where(
            StudioTeamMemberModel.owner_id == user_id,
            StudioTeamMemberModel.status != "suspended",
            StudioTeamMemberModel.role != "customer",
        )
    )

    since = datetime.now(timezone.utc) - timedelta(days=30)
    usage_rows = list(
        await session.execute(
            select(
                SubscriptionUsageEventModel.metric,
                func.coalesce(func.sum(SubscriptionUsageEventModel.quantity), 0),
            )
            .where(
                SubscriptionUsageEventModel.user_id == user_id,
                SubscriptionUsageEventModel.created_at >= since,
            )
            .group_by(SubscriptionUsageEventModel.metric)
        )
    )
    counts = {row[0]: int(row[1] or 0) for row in usage_rows}

    return LiveUsageSnapshot(
        storage_bytes=storage_bytes,
        storage_gb_used=round(storage_bytes / BYTES_PER_GB, 3),
        staff_seats_used=int(staff_count or 0),
        ai_requests_30d=counts.get("ai_request", 0),
        calls_created_30d=counts.get("call_created", 0),
        gallery_views_30d=counts.get("gallery_view", 0),
        security_events_30d=counts.get("security_event", 0),
    )


async def record_usage_event(
    session: AsyncSession,
    user_id: str,
    metric: str,
    quantity: int = 1,
    meta: dict[str, Any] | None = None,
) -> None:
    session.add(
        SubscriptionUsageEventModel(
            id=f"use-{uuid4().hex[:12]}",
            user_id=user_id,
            metric=metric,
            quantity=quantity,
            meta_json=meta or {},
            created_at=datetime.now(timezone.utc),
        )
    )
    await session.commit()


@dataclass
class ResolvedEntitlements:
    subscription: CreatorSubscriptionModel
    plan: SubscriptionPlanModel
    effective_plan: SubscriptionPlanModel
    promo: SubscriptionPromoSettingModel
    features: dict[str, bool]
    storage_limit_gb: int
    included_staff_seats: int
    extra_staff_seats: int
    total_staff_seats: int
    is_restricted: bool
    restriction_reason: str | None
    in_grace_period: bool
    grace_days_remaining: int | None
    trial_days_remaining: int | None
    trial_day_number: int | None
    trial_reminder_due: int | None


async def resolve_entitlements(
    session: AsyncSession,
    user_id: str,
    user_role: UserRole | str | None = None,
) -> ResolvedEntitlements:
    """Central entitlement resolver used by both API guards and UI state."""
    plans, promo = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans}
    sub = await get_or_create_creator_subscription(session, user_id)
    now = datetime.now(timezone.utc)

    plan = plans_by_code.get(sub.plan_code) or plans_by_code["starter"]
    effective_plan = plan
    is_restricted = False
    restriction_reason: str | None = None
    in_grace_period = False
    grace_days_remaining: int | None = None
    trial_days_remaining: int | None = None
    trial_day_number: int | None = None
    trial_reminder_due: int | None = None

    # Platform admins are never locked out of studio inspection tools.
    is_admin = user_role in (UserRole.ADMIN, "admin")

    if sub.status == "trialing":
        trial_tier = plans_by_code.get(promo.trial_feature_tier) or plans_by_code.get("business") or plan
        effective_plan = trial_tier
        if sub.trial_ends_at is not None:
            ends = sub.trial_ends_at if sub.trial_ends_at.tzinfo else sub.trial_ends_at.replace(tzinfo=timezone.utc)
            delta_secs = (ends - now).total_seconds()
            trial_days_remaining = max(0, int((delta_secs + 86399) // 86400))
            if sub.trial_started_at is not None:
                started = (
                    sub.trial_started_at
                    if sub.trial_started_at.tzinfo
                    else sub.trial_started_at.replace(tzinfo=timezone.utc)
                )
                trial_day_number = max(1, int((now - started).total_seconds() // 86400) + 1)
                reminders = sorted(int(d) for d in (promo.trial_reminder_days_json or [7, 21, 27]))
                due = [d for d in reminders if trial_day_number >= d]
                if due:
                    trial_reminder_due = due[-1]
            if delta_secs <= 0 and not is_admin:
                is_restricted = True
                restriction_reason = "Your 30-day Cabmora Flow Free Trial has ended. Choose a monthly plan to continue."
    elif sub.status == "past_due":
        if sub.grace_period_ends_at is not None:
            grace_end = (
                sub.grace_period_ends_at
                if sub.grace_period_ends_at.tzinfo
                else sub.grace_period_ends_at.replace(tzinfo=timezone.utc)
            )
            rem_secs = (grace_end - now).total_seconds()
            if rem_secs > 0:
                in_grace_period = True
                grace_days_remaining = max(1, int((rem_secs + 86399) // 86400))
            elif not is_admin:
                is_restricted = True
                restriction_reason = (
                    "Your 7-day payment recovery period has ended. Update your payment method to restore access."
                )
        elif not is_admin:
            is_restricted = True
            restriction_reason = "Payment failed. Update your payment method to restore your subscription."
    elif sub.status == "canceled" and not is_admin:
        if sub.current_period_end is None or (
            (sub.current_period_end if sub.current_period_end.tzinfo else sub.current_period_end.replace(tzinfo=timezone.utc))
            <= now
        ):
            is_restricted = True
            restriction_reason = "Your Cabmora Flow subscription is canceled. Reactivate a plan to resume."

    if is_admin:
        # Admins get full visibility while still inspecting their own plan accurately
        features = dict(effective_plan.features_json or {})
    elif is_restricted:
        # During restriction, keep core read-only billing/account access; block paid capabilities
        features = {item["key"]: False for item in FEATURE_CATALOG}
        features["business_dashboard"] = True
        features["payment_management"] = True
    else:
        features = dict(effective_plan.features_json or {})

    included_seats = effective_plan.included_staff_seats
    extra_seats = max(0, int(sub.extra_staff_seats or 0))
    return ResolvedEntitlements(
        subscription=sub,
        plan=plan,
        effective_plan=effective_plan,
        promo=promo,
        features=features,
        storage_limit_gb=effective_plan.storage_gb,
        included_staff_seats=included_seats,
        extra_staff_seats=extra_seats,
        total_staff_seats=included_seats + extra_seats,
        is_restricted=is_restricted,
        restriction_reason=restriction_reason,
        in_grace_period=in_grace_period,
        grace_days_remaining=grace_days_remaining,
        trial_days_remaining=trial_days_remaining,
        trial_day_number=trial_day_number,
        trial_reminder_due=trial_reminder_due,
    )


async def require_feature(
    session: AsyncSession,
    user_id: str,
    feature_key: str,
    user_role: UserRole | str | None = None,
) -> ResolvedEntitlements:
    """Backend API enforcement: raise HTTP 402/403 if the creator's plan lacks `feature_key`."""
    ent = await resolve_entitlements(session, user_id, user_role=user_role)
    if user_role in (UserRole.ADMIN, "admin"):
        return ent
    if ent.is_restricted:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=ent.restriction_reason or "Your Cabmora Flow subscription requires attention.",
        )
    if not ent.features.get(feature_key, False):
        feature_name = FEATURE_LABELS.get(feature_key, feature_key.replace("_", " ").title())
        needed = FEATURE_MIN_PLAN_NAME.get(feature_key, "a higher Cabmora Flow plan")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{feature_name} is available on {needed} and above. Upgrade your Cabmora Flow plan in Billing to unlock it.",
        )
    return ent


async def require_staff_seat_capacity(
    session: AsyncSession,
    user_id: str,
    user_role: UserRole | str | None = None,
) -> ResolvedEntitlements:
    """Enforce included + purchased additional staff seat limit (owner & clients excluded)."""
    ent = await resolve_entitlements(session, user_id, user_role=user_role)
    if user_role in (UserRole.ADMIN, "admin"):
        return ent
    if ent.is_restricted:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=ent.restriction_reason or "Subscription restricted.",
        )
    usage = await compute_creator_usage(session, user_id)
    if usage.staff_seats_used >= ent.total_staff_seats:
        extra_gbp = ent.effective_plan.extra_seat_price_minor / 100
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"You have used all {ent.total_staff_seats} additional staff seat(s) on your "
                f"{ent.effective_plan.name} plan ({ent.included_staff_seats} included + {ent.extra_staff_seats} add-on). "
                f"Add an extra staff seat for £{extra_gbp:.2f}/month in Billing without upgrading your plan, or upgrade your tier."
            ),
        )
    return ent


async def require_storage_capacity(
    session: AsyncSession,
    user_id: str,
    incoming_bytes: int,
    user_role: UserRole | str | None = None,
) -> ResolvedEntitlements:
    """Enforce storage vault limit in bytes before authorising an upload."""
    ent = await resolve_entitlements(session, user_id, user_role=user_role)
    if user_role in (UserRole.ADMIN, "admin"):
        return ent
    if ent.is_restricted:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=ent.restriction_reason or "Subscription restricted.",
        )
    usage = await compute_creator_usage(session, user_id)
    limit_bytes = ent.storage_limit_gb * BYTES_PER_GB
    if usage.storage_bytes + max(0, incoming_bytes) > limit_bytes:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"Storage limit reached: you are using {usage.storage_gb_used:.2f} GB of your "
                f"{ent.storage_limit_gb} GB {ent.effective_plan.name} plan allowance. "
                f"Free up space or upgrade your Cabmora Flow plan in Billing."
            ),
        )
    return ent


async def check_downgrade_blockers(
    session: AsyncSession,
    user_id: str,
    target_plan: SubscriptionPlanModel,
    extra_staff_seats: int,
) -> list[dict[str, Any]]:
    """Identify usage exceeding target plan allowances before allowing a downgrade."""
    usage = await compute_creator_usage(session, user_id)
    blockers: list[dict[str, Any]] = []

    if usage.storage_gb_used > target_plan.storage_gb:
        over_gb = round(usage.storage_gb_used - target_plan.storage_gb, 2)
        blockers.append(
            {
                "kind": "storage",
                "current": usage.storage_gb_used,
                "allowed": target_plan.storage_gb,
                "unit": "GB",
                "message": (
                    f"You are currently using {usage.storage_gb_used:.2f} GB, which is {over_gb:.2f} GB "
                    f"above the {target_plan.name} plan limit ({target_plan.storage_gb} GB). "
                    f"Archive or remove media before downgrading."
                ),
            }
        )

    allowed_seats = target_plan.included_staff_seats + max(0, extra_staff_seats)
    if usage.staff_seats_used > allowed_seats:
        needed_extra = usage.staff_seats_used - target_plan.included_staff_seats
        seat_gbp = target_plan.extra_seat_price_minor / 100
        blockers.append(
            {
                "kind": "staff_seats",
                "current": usage.staff_seats_used,
                "allowed": allowed_seats,
                "needed_extra_seats": needed_extra,
                "extra_seat_price_minor": target_plan.extra_seat_price_minor,
                "unit": "staff seats",
                "message": (
                    f"You have {usage.staff_seats_used} active staff members, which exceeds "
                    f"{target_plan.name}'s {target_plan.included_staff_seats} included seat(s) + "
                    f"{extra_staff_seats} add-on seat(s). Remove staff or add {needed_extra - extra_staff_seats} "
                    f"extra seat(s) at £{seat_gbp:.2f}/month each."
                ),
            }
        )

    return blockers


async def count_founding_members(session: AsyncSession) -> int:
    total = await session.scalar(
        select(func.count(CreatorSubscriptionModel.id)).where(
            CreatorSubscriptionModel.founding_member.is_(True)
        )
    )
    return int(total or 0)
