from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentActiveUserDep, CurrentAdminDep
from app.api.schemas.subscriptions import (
    AdminSubscriberRowDto,
    AdminSubscriptionsOverviewResponse,
    AdminUpdatePlanRequest,
    AdminUpdatePromoRequest,
    AdminUpdateSubscriberRequest,
    CancelSubscriptionRequest,
    ChangePlanRequest,
    ChangePlanResponse,
    CreatorSubscriptionDetailResponse,
    DowngradeBlockerDto,
    PublicSubscriptionCatalogResponse,
    SubscriptionBillingEventDto,
    SubscriptionFeatureMetaDto,
    SubscriptionPlanDto,
    SubscriptionPromoSettingsDto,
    SubscriptionUsageDto,
    UpdateExtraSeatsRequest,
    UpdatePaymentMethodRequest,
)
from app.application.services.entitlements import (
    FEATURE_CATALOG,
    PAYMENT_FAILURE_GRACE_DAYS,
    check_downgrade_blockers,
    compute_creator_usage,
    count_founding_members,
    ensure_subscription_catalog,
    get_or_create_creator_subscription,
    resolve_entitlements,
)
from app.domain.entities.user import UserRole
from app.infrastructure.database import get_session
from app.infrastructure.models.subscription import (
    CreatorSubscriptionModel,
    SubscriptionBillingEventModel,
    SubscriptionPlanModel,
    SubscriptionPromoSettingModel,
)
from app.infrastructure.models.user import UserModel

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])
admin_router = APIRouter(prefix="/admin/subscriptions", tags=["admin-subscriptions"])


YEARLY_DISCOUNT_PERCENT = 20


def _yearly_price_minor(monthly_minor: int) -> int:
    return round(monthly_minor * 12 * (100 - YEARLY_DISCOUNT_PERCENT) / 100)


def _plan_dto(p: SubscriptionPlanModel) -> SubscriptionPlanDto:
    return SubscriptionPlanDto(
        code=p.code,
        name=p.name,
        tagline=p.tagline or "",
        monthly_price_minor=p.monthly_price_minor,
        yearly_price_minor=_yearly_price_minor(p.monthly_price_minor),
        yearly_discount_percent=YEARLY_DISCOUNT_PERCENT,
        currency=p.currency or "GBP",
        storage_gb=p.storage_gb,
        included_staff_seats=p.included_staff_seats,
        extra_seat_price_minor=p.extra_seat_price_minor,
        features=dict(p.features_json or {}),
        sort_order=p.sort_order,
        is_active=bool(p.is_active),
    )


def _promo_dto(
    promo: SubscriptionPromoSettingModel,
    claimed_count: int,
) -> SubscriptionPromoSettingsDto:
    max_customers = int(promo.founding_max_customers or 100)
    return SubscriptionPromoSettingsDto(
        trial_enabled=bool(promo.trial_enabled),
        trial_days=int(promo.trial_days or 30),
        trial_card_required=bool(promo.trial_card_required),
        trial_feature_tier=promo.trial_feature_tier or "business",
        trial_reminder_days=list(promo.trial_reminder_days_json or [7, 21, 27]),
        founding_offer_enabled=bool(promo.founding_offer_enabled),
        founding_discount_percent=int(promo.founding_discount_percent or 30),
        founding_duration_months=int(promo.founding_duration_months or 3),
        founding_max_customers=max_customers,
        founding_claimed_count=claimed_count,
        founding_spots_remaining=max(0, max_customers - claimed_count),
    )


def _feature_meta_dtos() -> list[SubscriptionFeatureMetaDto]:
    return [SubscriptionFeatureMetaDto(**item) for item in FEATURE_CATALOG]


async def _build_creator_subscription_detail(
    session: AsyncSession,
    user_id: str,
    user_role: UserRole | str | None = None,
) -> CreatorSubscriptionDetailResponse:
    plans, promo = await ensure_subscription_catalog(session)
    ent = await resolve_entitlements(session, user_id, user_role=user_role)
    usage = await compute_creator_usage(session, user_id)
    claimed_founding = await count_founding_members(session)
    promo_dto = _promo_dto(promo, claimed_founding)

    sub = ent.subscription
    base_minor = ent.plan.monthly_price_minor
    seat_minor = ent.plan.extra_seat_price_minor
    monthly_total_minor = base_minor + (ent.extra_staff_seats * seat_minor)

    founding_eligible_now = (
        promo_dto.founding_offer_enabled
        and promo_dto.founding_spots_remaining > 0
        and not sub.founding_member
        and sub.status == "trialing"
    )
    active_discount_pct = (
        promo_dto.founding_discount_percent
        if (sub.founding_member and sub.founding_months_remaining > 0)
        else (promo_dto.founding_discount_percent if founding_eligible_now else 0)
    )
    discount_minor = round(monthly_total_minor * active_discount_pct / 100) if active_discount_pct else 0
    discounted_total_minor = max(0, monthly_total_minor - discount_minor)

    events = list(
        await session.scalars(
            select(SubscriptionBillingEventModel)
            .where(SubscriptionBillingEventModel.user_id == user_id)
            .order_by(SubscriptionBillingEventModel.created_at.desc())
            .limit(40)
        )
    )

    storage_pct = (
        min(100.0, round((usage.storage_gb_used / ent.storage_limit_gb) * 100.0, 1))
        if ent.storage_limit_gb > 0
        else 0.0
    )

    status_literal = (
        sub.status
        if sub.status in ("trialing", "active", "past_due", "canceled")
        else "active"
    )

    return CreatorSubscriptionDetailResponse(
        id=sub.id,
        user_id=sub.user_id,
        plan_code=ent.plan.code,
        plan_name=ent.plan.name,
        effective_plan_code=ent.effective_plan.code,
        effective_plan_name=ent.effective_plan.name,
        status=status_literal,  # type: ignore[arg-type]
        billing_cycle="yearly" if getattr(sub, "billing_cycle", "monthly") == "yearly" else "monthly",
        yearly_discount_percent=YEARLY_DISCOUNT_PERCENT,
        currency="GBP",
        monthly_base_minor=base_minor,
        extra_staff_seats=ent.extra_staff_seats,
        extra_seat_price_minor=seat_minor,
        monthly_total_minor=monthly_total_minor,
        discounted_monthly_total_minor=discounted_total_minor,
        founding_member=bool(sub.founding_member),
        founding_months_remaining=int(sub.founding_months_remaining or 0),
        founding_eligible_now=founding_eligible_now,
        founding_discount_percent=promo_dto.founding_discount_percent,
        trial_started_at=sub.trial_started_at,
        trial_ends_at=sub.trial_ends_at,
        trial_days_remaining=ent.trial_days_remaining,
        trial_day_number=ent.trial_day_number,
        trial_reminder_due=ent.trial_reminder_due,
        current_period_start=sub.current_period_start,
        current_period_end=sub.current_period_end,
        cancel_at_period_end=bool(sub.cancel_at_period_end),
        canceled_at=sub.canceled_at,
        payment_method_brand=sub.payment_method_brand or "",
        payment_method_last4=sub.payment_method_last4 or "",
        payment_failed_at=sub.payment_failed_at,
        grace_period_ends_at=sub.grace_period_ends_at,
        in_grace_period=ent.in_grace_period,
        grace_days_remaining=ent.grace_days_remaining,
        is_restricted=ent.is_restricted,
        restriction_reason=ent.restriction_reason,
        features=ent.features,
        usage=SubscriptionUsageDto(
            storage_bytes=usage.storage_bytes,
            storage_gb_used=usage.storage_gb_used,
            storage_limit_gb=ent.storage_limit_gb,
            storage_percent=storage_pct,
            staff_seats_used=usage.staff_seats_used,
            included_staff_seats=ent.included_staff_seats,
            extra_staff_seats=ent.extra_staff_seats,
            total_staff_seats=ent.total_staff_seats,
            ai_requests_30d=usage.ai_requests_30d,
            calls_created_30d=usage.calls_created_30d,
            gallery_views_30d=usage.gallery_views_30d,
            security_events_30d=usage.security_events_30d,
        ),
        plans=[_plan_dto(p) for p in plans if p.is_active],
        feature_catalog=_feature_meta_dtos(),
        promo=promo_dto,
        billing_history=[
            SubscriptionBillingEventDto(
                id=ev.id,
                event_type=ev.event_type,
                description=ev.description,
                amount_minor=ev.amount_minor,
                discount_applied_minor=ev.discount_applied_minor,
                currency=ev.currency or "GBP",
                status=ev.status,
                created_at=ev.created_at,
            )
            for ev in events
        ],
    )


# ── Public Pricing Catalog (Monthly GBP Only) ────────────────────────────────


@router.get("/plans", response_model=PublicSubscriptionCatalogResponse)
async def get_public_subscription_catalog(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PublicSubscriptionCatalogResponse:
    plans, promo = await ensure_subscription_catalog(session)
    claimed = await count_founding_members(session)
    return PublicSubscriptionCatalogResponse(
        billing_cycle="monthly",
        currency="GBP",
        plans=[_plan_dto(p) for p in plans if p.is_active],
        feature_catalog=_feature_meta_dtos(),
        promo=_promo_dto(promo, claimed),
    )


# ── Creator Self-Service Subscription Management ─────────────────────────────


@router.get("/me", response_model=CreatorSubscriptionDetailResponse)
async def get_my_subscription(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorSubscriptionDetailResponse:
    return await _build_creator_subscription_detail(session, str(actor.id), actor.role)


@router.post("/me/change-plan", response_model=ChangePlanResponse)
async def change_my_plan(
    body: ChangePlanRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChangePlanResponse:
    plans, promo = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans if p.is_active}
    target_plan = plans_by_code.get(body.plan_code)
    if target_plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Selected subscription plan is not available.",
        )

    sub = await get_or_create_creator_subscription(session, str(actor.id))
    current_plan = plans_by_code.get(sub.plan_code) or plans_by_code["starter"]

    # Check downgrade safety against current live usage
    blockers = await check_downgrade_blockers(
        session, str(actor.id), target_plan, int(sub.extra_staff_seats or 0)
    )
    if blockers:
        # If the ONLY blocker is staff seats and caller explicitly opted to add seats, allow it cleanly!
        only_seat_blocker = all(b["kind"] == "staff_seats" for b in blockers)
        if only_seat_blocker and body.auto_purchase_extra_seats:
            needed = max(int(b.get("needed_extra_seats") or 0) for b in blockers)
            sub.extra_staff_seats = max(int(sub.extra_staff_seats or 0), needed)
        else:
            detail = await _build_creator_subscription_detail(session, str(actor.id), actor.role)
            return ChangePlanResponse(
                changed=False,
                message="Current usage exceeds the selected plan allowance. Resolve the items below or add extra capacity.",
                downgrade_blockers=[DowngradeBlockerDto(**b) for b in blockers],
                subscription=detail,
            )

    now = datetime.now(timezone.utc)
    was_trialing = sub.status == "trialing"
    is_upgrade = target_plan.monthly_price_minor >= current_plan.monthly_price_minor

    # Founding Members launch offer: 30% off first 3 paid months for first 100 paying customers
    discount_minor = 0
    claimed = await count_founding_members(session)
    if (
        body.apply_founding_offer
        and promo.founding_offer_enabled
        and not sub.founding_member
        and claimed < int(promo.founding_max_customers or 100)
        and (was_trialing or sub.status == "canceled")
    ):
        sub.founding_member = True
        sub.founding_months_remaining = int(promo.founding_duration_months or 3)

    is_yearly = body.billing_cycle == "yearly"
    monthly_gross_minor = target_plan.monthly_price_minor + (
        int(sub.extra_staff_seats or 0) * target_plan.extra_seat_price_minor
    )
    gross_minor = _yearly_price_minor(monthly_gross_minor) if is_yearly else monthly_gross_minor
    if sub.founding_member and sub.founding_months_remaining > 0:
        pct = int(promo.founding_discount_percent or 30)
        discount_minor = round(gross_minor * pct / 100)
    net_minor = max(0, gross_minor - discount_minor)

    sub.plan_code = target_plan.code
    sub.billing_cycle = "yearly" if is_yearly else "monthly"
    sub.status = "active"
    sub.cancel_at_period_end = False
    sub.canceled_at = None
    sub.payment_failed_at = None
    sub.grace_period_ends_at = None
    sub.current_period_start = now
    sub.current_period_end = now + timedelta(days=365 if is_yearly else 30)
    sub.updated_at = now

    event_type = "plan_upgrade" if is_upgrade else "plan_downgrade"
    cycle_label = (
        f"£{_yearly_price_minor(target_plan.monthly_price_minor) / 100:.2f}/year (20% off)"
        if is_yearly
        else f"£{target_plan.monthly_price_minor / 100:.2f}/month"
    )
    desc = f"Switched to Cabmora Flow {target_plan.name} ({cycle_label})"
    if discount_minor > 0:
        desc += f" — Founding Members {promo.founding_discount_percent}% off applied"

    session.add(
        SubscriptionBillingEventModel(
            id=f"sbe-{uuid4().hex[:12]}",
            user_id=str(actor.id),
            subscription_id=sub.id,
            event_type=event_type,
            description=desc,
            amount_minor=net_minor,
            discount_applied_minor=discount_minor,
            currency="GBP",
            status="paid",
            created_at=now,
        )
    )
    await session.commit()
    detail = await _build_creator_subscription_detail(session, str(actor.id), actor.role)
    return ChangePlanResponse(
        changed=True,
        message=(
            f"Your Cabmora Flow plan is now {target_plan.name} "
            f"({'yearly GBP — 20% off' if is_yearly else 'monthly GBP'})."
        ),
        downgrade_blockers=[],
        subscription=detail,
    )


@router.post("/me/extra-seats", response_model=CreatorSubscriptionDetailResponse)
async def update_my_extra_seats(
    body: UpdateExtraSeatsRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorSubscriptionDetailResponse:
    """Purchase or reduce additional staff seats without upgrading subscription tier."""
    plans, _ = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans}
    sub = await get_or_create_creator_subscription(session, str(actor.id))
    plan = plans_by_code.get(sub.plan_code) or plans_by_code["starter"]

    usage = await compute_creator_usage(session, str(actor.id))
    min_extra_required = max(0, usage.staff_seats_used - plan.included_staff_seats)
    if body.extra_staff_seats < min_extra_required:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"You currently have {usage.staff_seats_used} active staff members. "
                f"Remove staff members first before reducing below {min_extra_required} extra seat(s)."
            ),
        )

    prev = int(sub.extra_staff_seats or 0)
    delta = body.extra_staff_seats - prev
    now = datetime.now(timezone.utc)
    sub.extra_staff_seats = body.extra_staff_seats
    sub.updated_at = now

    if delta != 0:
        charge_minor = max(0, delta * plan.extra_seat_price_minor)
        verb = "Added" if delta > 0 else "Removed"
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=str(actor.id),
                subscription_id=sub.id,
                event_type="seat_addon",
                description=(
                    f"{verb} {abs(delta)} additional staff seat(s) on {plan.name} "
                    f"(£{plan.extra_seat_price_minor / 100:.2f}/seat/month)"
                ),
                amount_minor=charge_minor,
                discount_applied_minor=0,
                currency="GBP",
                status="paid",
                created_at=now,
            )
        )
    await session.commit()
    return await _build_creator_subscription_detail(session, str(actor.id), actor.role)


@router.post("/me/payment-method", response_model=CreatorSubscriptionDetailResponse)
async def update_my_payment_method(
    body: UpdatePaymentMethodRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorSubscriptionDetailResponse:
    """Update payment card on file; automatically recovers a past_due subscription."""
    plans, _ = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans}
    sub = await get_or_create_creator_subscription(session, str(actor.id))
    plan = plans_by_code.get(sub.plan_code) or plans_by_code["starter"]
    now = datetime.now(timezone.utc)

    was_past_due = sub.status == "past_due"
    sub.payment_method_brand = body.brand.strip()
    sub.payment_method_last4 = body.last4.strip()
    if was_past_due:
        sub.status = "active"
        sub.payment_failed_at = None
        sub.grace_period_ends_at = None
        total_minor = plan.monthly_price_minor + (
            int(sub.extra_staff_seats or 0) * plan.extra_seat_price_minor
        )
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=str(actor.id),
                subscription_id=sub.id,
                event_type="payment_recovered",
                description=f"Payment recovered using {sub.payment_method_brand} •••• {sub.payment_method_last4}",
                amount_minor=total_minor,
                discount_applied_minor=0,
                currency="GBP",
                status="paid",
                created_at=now,
            )
        )
    sub.updated_at = now
    await session.commit()
    return await _build_creator_subscription_detail(session, str(actor.id), actor.role)


@router.post("/me/cancel", response_model=CreatorSubscriptionDetailResponse)
async def cancel_or_reactivate_subscription(
    body: CancelSubscriptionRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorSubscriptionDetailResponse:
    sub = await get_or_create_creator_subscription(session, str(actor.id))
    now = datetime.now(timezone.utc)
    if body.cancel_at_period_end:
        sub.cancel_at_period_end = True
        sub.canceled_at = now
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=str(actor.id),
                subscription_id=sub.id,
                event_type="cancellation",
                description="Scheduled subscription cancellation at end of current monthly billing period",
                amount_minor=0,
                discount_applied_minor=0,
                currency="GBP",
                status="paid",
                created_at=now,
            )
        )
    else:
        sub.cancel_at_period_end = False
        sub.canceled_at = None
        if sub.status == "canceled":
            sub.status = "active"
            sub.current_period_start = now
            sub.current_period_end = now + timedelta(days=30)
    sub.updated_at = now
    await session.commit()
    return await _build_creator_subscription_detail(session, str(actor.id), actor.role)


# ── Admin Subscription & Plan Governance ─────────────────────────────────────


@admin_router.get("/overview", response_model=AdminSubscriptionsOverviewResponse)
async def admin_subscriptions_overview(
    _admin: CurrentAdminDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AdminSubscriptionsOverviewResponse:
    plans, promo = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans}

    # Ensure every creator account has a visible subscription row for admin oversight
    creator_users = list(
        await session.scalars(
            select(UserModel)
            .where(UserModel.role == UserRole.CREATOR.value)
            .order_by(UserModel.created_at.desc())
        )
    )
    for u in creator_users:
        await get_or_create_creator_subscription(session, u.id)

    sub_rows = list(
        await session.scalars(
            select(CreatorSubscriptionModel).order_by(CreatorSubscriptionModel.updated_at.desc())
        )
    )
    user_ids = [s.user_id for s in sub_rows]
    users_by_id: dict[str, UserModel] = {}
    if user_ids:
        urows = list(await session.scalars(select(UserModel).where(UserModel.id.in_(user_ids))))
        users_by_id = {u.id: u for u in urows}

    subscribers: list[AdminSubscriberRowDto] = []
    active_paid = 0
    trialing = 0
    past_due = 0
    canceled = 0
    mrr_minor = 0

    for sub in sub_rows:
        u = users_by_id.get(sub.user_id)
        if u is None:
            continue
        plan = plans_by_code.get(sub.plan_code) or plans_by_code["starter"]
        usage = await compute_creator_usage(session, sub.user_id)
        extra_seats = max(0, int(sub.extra_staff_seats or 0))
        monthly_total = plan.monthly_price_minor + (extra_seats * plan.extra_seat_price_minor)

        if sub.status == "active":
            active_paid += 1
            if sub.founding_member and sub.founding_months_remaining > 0:
                mrr_minor += round(monthly_total * (100 - int(promo.founding_discount_percent or 30)) / 100)
            else:
                mrr_minor += monthly_total
        elif sub.status == "trialing":
            trialing += 1
        elif sub.status == "past_due":
            past_due += 1
        elif sub.status == "canceled":
            canceled += 1

        effective_plan = (
            plans_by_code.get(promo.trial_feature_tier) or plan
            if sub.status == "trialing"
            else plan
        )

        subscribers.append(
            AdminSubscriberRowDto(
                subscription_id=sub.id,
                user_id=sub.user_id,
                full_name=f"{u.first_name or ''} {u.last_name or ''}".strip() or u.email,
                email=u.email,
                plan_code=plan.code,
                plan_name=plan.name,
                status=sub.status,
                extra_staff_seats=extra_seats,
                monthly_total_minor=monthly_total,
                founding_member=bool(sub.founding_member),
                founding_months_remaining=int(sub.founding_months_remaining or 0),
                storage_gb_used=usage.storage_gb_used,
                storage_limit_gb=effective_plan.storage_gb,
                staff_seats_used=usage.staff_seats_used,
                total_staff_seats=effective_plan.included_staff_seats + extra_seats,
                ai_requests_30d=usage.ai_requests_30d,
                calls_created_30d=usage.calls_created_30d,
                trial_ends_at=sub.trial_ends_at,
                grace_period_ends_at=sub.grace_period_ends_at,
                payment_failed_at=sub.payment_failed_at,
                updated_at=sub.updated_at,
            )
        )

    claimed = await count_founding_members(session)
    return AdminSubscriptionsOverviewResponse(
        total_subscribers=len(subscribers),
        active_paid_count=active_paid,
        trialing_count=trialing,
        past_due_count=past_due,
        canceled_count=canceled,
        mrr_minor=mrr_minor,
        currency="GBP",
        plans=[_plan_dto(p) for p in plans],
        feature_catalog=_feature_meta_dtos(),
        promo=_promo_dto(promo, claimed),
        subscribers=subscribers,
    )


@admin_router.patch("/plans/{plan_code}", response_model=SubscriptionPlanDto)
async def admin_update_plan(
    plan_code: str,
    body: AdminUpdatePlanRequest,
    _admin: CurrentAdminDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SubscriptionPlanDto:
    await ensure_subscription_catalog(session)
    plan = await session.get(SubscriptionPlanModel, plan_code)
    if plan is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found.")
    if body.name is not None:
        plan.name = body.name.strip()
    if body.tagline is not None:
        plan.tagline = body.tagline.strip()
    if body.monthly_price_minor is not None:
        plan.monthly_price_minor = body.monthly_price_minor
    if body.storage_gb is not None:
        plan.storage_gb = body.storage_gb
    if body.included_staff_seats is not None:
        plan.included_staff_seats = body.included_staff_seats
    if body.extra_seat_price_minor is not None:
        plan.extra_seat_price_minor = body.extra_seat_price_minor
    if body.features is not None:
        merged = dict(plan.features_json or {})
        merged.update({k: bool(v) for k, v in body.features.items()})
        plan.features_json = merged
    if body.is_active is not None:
        plan.is_active = body.is_active
    plan.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(plan)
    return _plan_dto(plan)


@admin_router.patch("/promo", response_model=SubscriptionPromoSettingsDto)
async def admin_update_promo(
    body: AdminUpdatePromoRequest,
    _admin: CurrentAdminDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SubscriptionPromoSettingsDto:
    _, promo = await ensure_subscription_catalog(session)
    if body.trial_enabled is not None:
        promo.trial_enabled = body.trial_enabled
    if body.trial_days is not None:
        promo.trial_days = body.trial_days
    if body.trial_card_required is not None:
        promo.trial_card_required = body.trial_card_required
    if body.trial_feature_tier is not None:
        promo.trial_feature_tier = body.trial_feature_tier
    if body.trial_reminder_days is not None:
        promo.trial_reminder_days_json = sorted({max(1, int(d)) for d in body.trial_reminder_days})
    if body.founding_offer_enabled is not None:
        promo.founding_offer_enabled = body.founding_offer_enabled
    if body.founding_discount_percent is not None:
        promo.founding_discount_percent = body.founding_discount_percent
    if body.founding_duration_months is not None:
        promo.founding_duration_months = body.founding_duration_months
    if body.founding_max_customers is not None:
        promo.founding_max_customers = body.founding_max_customers
    promo.updated_at = datetime.now(timezone.utc)
    await session.commit()
    claimed = await count_founding_members(session)
    return _promo_dto(promo, claimed)


@admin_router.patch("/subscribers/{user_id}", response_model=CreatorSubscriptionDetailResponse)
async def admin_update_subscriber(
    user_id: str,
    body: AdminUpdateSubscriberRequest,
    _admin: CurrentAdminDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorSubscriptionDetailResponse:
    _, promo = await ensure_subscription_catalog(session)
    sub = await get_or_create_creator_subscription(session, user_id)
    now = datetime.now(timezone.utc)

    if body.plan_code is not None:
        sub.plan_code = body.plan_code
    if body.status is not None:
        sub.status = body.status
    if body.extra_staff_seats is not None:
        sub.extra_staff_seats = body.extra_staff_seats
    if body.extend_trial_days is not None:
        base_end = sub.trial_ends_at if (sub.trial_ends_at and sub.trial_ends_at > now) else now
        sub.status = "trialing"
        sub.trial_ends_at = base_end + timedelta(days=body.extend_trial_days)
        sub.current_period_end = sub.trial_ends_at
    if body.grant_founding_offer is True:
        sub.founding_member = True
        sub.founding_months_remaining = int(promo.founding_duration_months or 3)
    elif body.grant_founding_offer is False:
        sub.founding_member = False
        sub.founding_months_remaining = 0

    if body.trigger_payment_failure:
        sub.status = "past_due"
        sub.payment_failed_at = now
        sub.grace_period_ends_at = now + timedelta(days=PAYMENT_FAILURE_GRACE_DAYS)
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=user_id,
                subscription_id=sub.id,
                event_type="payment_failed",
                description=(
                    f"Monthly GBP payment failed — {PAYMENT_FAILURE_GRACE_DAYS}-day recovery period started"
                ),
                amount_minor=0,
                discount_applied_minor=0,
                currency="GBP",
                status="failed",
                created_at=now,
            )
        )
    elif body.recover_payment:
        sub.status = "active"
        sub.payment_failed_at = None
        sub.grace_period_ends_at = None
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=user_id,
                subscription_id=sub.id,
                event_type="payment_recovered",
                description="Payment marked recovered by Cabmora administrator",
                amount_minor=0,
                discount_applied_minor=0,
                currency="GBP",
                status="paid",
                created_at=now,
            )
        )

    sub.updated_at = now
    await session.commit()
    return await _build_creator_subscription_detail(session, user_id, UserRole.CREATOR)
