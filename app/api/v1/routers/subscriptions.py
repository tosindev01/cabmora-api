import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentActiveUserDep, CurrentAdminDep
from app.core.config import get_settings
from app.api.schemas.subscriptions import (
    AdminSubscriberRowDto,
    AdminSubscriptionsOverviewResponse,
    AdminUpdatePlanRequest,
    AdminUpdatePromoRequest,
    AdminUpdateSubscriberRequest,
    BillingPortalResponse,
    CancelSubscriptionRequest,
    ChangePlanRequest,
    ChangePlanResponse,
    CreatorSubscriptionDetailResponse,
    DowngradeBlockerDto,
    PublicSubscriptionCatalogResponse,
    SubscriptionBillingEventDto,
    SubscriptionCheckoutResponse,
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


STRIPE_API_BASE = "https://api.stripe.com/v1"
_logger = logging.getLogger(__name__)


async def _ensure_stripe_customer(
    *,
    secret_key: str,
    sub: CreatorSubscriptionModel,
    email: str,
    full_name: str,
) -> str:
    if sub.stripe_customer_id:
        return sub.stripe_customer_id
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(
            f"{STRIPE_API_BASE}/customers",
            auth=(secret_key, ""),
            data={
                "email": email,
                "name": full_name or email,
                "metadata[cabmora_user_id]": sub.user_id,
            },
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Stripe customer creation failed ({resp.status_code}).",
        )
    cid = str(resp.json().get("id") or "")
    sub.stripe_customer_id = cid
    return cid


@router.post("/me/checkout", response_model=SubscriptionCheckoutResponse)
async def create_subscription_checkout(
    body: ChangePlanRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SubscriptionCheckoutResponse:
    """Start a real Stripe Checkout Session for a Cabmora Flow subscription plan.

    If `STRIPE_SECRET_KEY` is not yet configured in the environment, falls back
    gracefully to direct local plan activation so testing works seamlessly.
    """
    settings = get_settings()
    stripe_key = (settings.stripe_secret_key or "").strip()

    plans, promo = await ensure_subscription_catalog(session)
    plans_by_code = {p.code: p for p in plans}
    target_plan = plans_by_code.get(body.plan_code)
    if target_plan is None or not target_plan.is_active:
        raise HTTPException(status_code=404, detail="Selected subscription plan is not available.")

    sub = await get_or_create_creator_subscription(session, str(actor.id))

    # Enforce downgrade blockers before creating a checkout session
    blockers = await check_downgrade_blockers(session, str(actor.id), target_plan)
    if blockers and not (
        body.auto_purchase_extra_seats and all(b["kind"] == "staff_seats" for b in blockers)
    ):
        detail = await _build_creator_subscription_detail(session, str(actor.id), actor.role)
        return SubscriptionCheckoutResponse(
            mode="direct",
            checkout_url=None,
            session_id=None,
            message="Downgrade blocked until storage or staff seat usage fits the selected tier.",
            downgrade_blockers=[DowngradeBlockerDto(**b) for b in blockers],
            subscription=detail,
        )

    if not stripe_key:
        # Seamless fallback when Stripe keys are not yet configured in the environment
        direct_res = await change_my_plan(body=body, actor=actor, session=session)
        return SubscriptionCheckoutResponse(
            mode="direct",
            checkout_url=None,
            session_id=None,
            message=direct_res.message,
            downgrade_blockers=direct_res.downgrade_blockers,
            subscription=direct_res.subscription,
        )

    is_yearly = body.billing_cycle == "yearly"
    unit_amount = (
        _yearly_price_minor(target_plan.monthly_price_minor)
        if is_yearly
        else target_plan.monthly_price_minor
    )
    interval = "year" if is_yearly else "month"

    # Apply Founding Members 30% discount if eligible on first paid checkout
    founding_claimed = await count_founding_members(session)
    apply_founding = (
        body.apply_founding_offer
        and promo.founding_offer_enabled
        and (sub.founding_member or founding_claimed < promo.founding_max_customers)
        and (not sub.founding_member or sub.founding_months_remaining > 0)
    )
    if apply_founding and not is_yearly:
        unit_amount = max(
            100,
            unit_amount - int(round(unit_amount * (promo.founding_discount_percent / 100.0))),
        )

    customer_id = await _ensure_stripe_customer(
        secret_key=stripe_key,
        sub=sub,
        email=actor.email,
        full_name=actor.full_name or actor.email,
    )
    await session.commit()

    base_url = settings.public_base_url.rstrip("/")
    form_data: dict[str, str] = {
        "mode": "subscription",
        "customer": customer_id,
        "success_url": f"{base_url}/subscription?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base_url}/subscription?checkout=cancelled",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "gbp",
        "line_items[0][price_data][unit_amount]": str(unit_amount),
        "line_items[0][price_data][recurring][interval]": interval,
        "line_items[0][price_data][product_data][name]": f"Cabmora Flow {target_plan.name} ({'Yearly · 20% Off' if is_yearly else 'Monthly'})",
        "line_items[0][price_data][product_data][description]": target_plan.tagline or f"{target_plan.storage_gb}GB vault & {target_plan.included_staff_seats} staff seat(s)",
        "metadata[kind]": "creator_subscription",
        "metadata[user_id]": str(actor.id),
        "metadata[plan_code]": target_plan.code,
        "metadata[billing_cycle]": body.billing_cycle,
        "metadata[apply_founding]": "1" if apply_founding else "0",
        "subscription_data[metadata][kind]": "creator_subscription",
        "subscription_data[metadata][user_id]": str(actor.id),
        "subscription_data[metadata][plan_code]": target_plan.code,
        "subscription_data[metadata][billing_cycle]": body.billing_cycle,
    }

    extra_seats = int(sub.extra_staff_seats or 0)
    if extra_seats > 0:
        seat_unit = (
            _yearly_price_minor(target_plan.extra_seat_price_minor)
            if is_yearly
            else target_plan.extra_seat_price_minor
        )
        form_data["line_items[1][quantity]"] = str(extra_seats)
        form_data["line_items[1][price_data][currency]"] = "gbp"
        form_data["line_items[1][price_data][unit_amount]"] = str(seat_unit)
        form_data["line_items[1][price_data][recurring][interval]"] = interval
        form_data["line_items[1][price_data][product_data][name]"] = "Cabmora Flow Additional Staff Seat"

    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(
            f"{STRIPE_API_BASE}/checkout/sessions",
            auth=(stripe_key, ""),
            data=form_data,
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Stripe Checkout session failed ({resp.status_code}): {resp.text[:200]}",
        )
    data = resp.json()
    return SubscriptionCheckoutResponse(
        mode="stripe",
        checkout_url=data.get("url"),
        session_id=data.get("id"),
        message="Redirecting to secure Stripe Checkout…",
        downgrade_blockers=[],
        subscription=None,
    )


@router.post("/me/billing-portal", response_model=BillingPortalResponse)
async def create_stripe_billing_portal(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BillingPortalResponse:
    """Open Stripe's hosted Billing Portal so creators can manage cards and download Stripe receipts."""
    settings = get_settings()
    stripe_key = (settings.stripe_secret_key or "").strip()
    if not stripe_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Stripe Billing Portal requires STRIPE_SECRET_KEY to be configured.",
        )
    sub = await get_or_create_creator_subscription(session, str(actor.id))
    customer_id = await _ensure_stripe_customer(
        secret_key=stripe_key,
        sub=sub,
        email=actor.email,
        full_name=actor.full_name or actor.email,
    )
    await session.commit()
    base_url = settings.public_base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(
            f"{STRIPE_API_BASE}/billing_portal/sessions",
            auth=(stripe_key, ""),
            data={
                "customer": customer_id,
                "return_url": f"{base_url}/subscription",
            },
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Stripe Billing Portal could not be opened ({resp.status_code}).",
        )
    return BillingPortalResponse(url=str(resp.json().get("url") or ""))


def _verify_stripe_signature(payload: bytes, signature_header: str, secret: str) -> bool:
    if not signature_header or not secret:
        return False
    parts = {}
    for item in signature_header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts.setdefault(k.strip(), []).append(v.strip())
    ts_list = parts.get("t") or []
    sigs = parts.get("v1") or []
    if not ts_list or not sigs:
        return False
    try:
        ts_val = int(ts_list[0])
    except ValueError:
        return False
    if abs(time.time() - ts_val) > 300:
        return False
    signed = f"{ts_val}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in sigs)


async def handle_stripe_subscription_webhook(
    session: AsyncSession,
    *,
    payload: bytes,
    signature: str,
) -> bool:
    """Process Stripe subscription lifecycle webhooks. Returns True if handled as a creator subscription event."""
    settings = get_settings()
    secret = (settings.stripe_webhook_secret or "").strip()
    if secret and not _verify_stripe_signature(payload, signature, secret):
        return False
    try:
        event = json.loads(payload.decode("utf-8"))
    except Exception:
        return False

    event_type = str(event.get("type") or "")
    obj = (event.get("data") or {}).get("object") or {}
    meta = obj.get("metadata") or {}
    now = datetime.now(timezone.utc)

    # 1. Subscription Checkout Completed
    if event_type == "checkout.session.completed" and meta.get("kind") == "creator_subscription":
        user_id = str(meta.get("user_id") or "")
        plan_code = str(meta.get("plan_code") or "starter")
        billing_cycle = "yearly" if meta.get("billing_cycle") == "yearly" else "monthly"
        if not user_id:
            return True
        sub = await get_or_create_creator_subscription(session, user_id)
        sub.plan_code = plan_code
        sub.billing_cycle = billing_cycle
        sub.status = "active"
        sub.stripe_customer_id = obj.get("customer") or sub.stripe_customer_id
        sub.stripe_subscription_id = obj.get("subscription") or sub.stripe_subscription_id
        sub.payment_failed_at = None
        sub.grace_period_ends_at = None
        sub.cancel_at_period_end = False
        sub.current_period_start = now
        sub.current_period_end = now + timedelta(days=365 if billing_cycle == "yearly" else 30)
        if meta.get("apply_founding") == "1" and not sub.founding_member:
            _, promo = await ensure_subscription_catalog(session)
            sub.founding_member = True
            sub.founding_months_remaining = max(0, promo.founding_duration_months - 1)
        sub.updated_at = now
        amount_total = int(obj.get("amount_total") or 0)
        session.add(
            SubscriptionBillingEventModel(
                id=f"sbe-{uuid4().hex[:12]}",
                user_id=user_id,
                subscription_id=sub.id,
                event_type="stripe_subscription_activated",
                description=f"Stripe Checkout paid — Cabmora Flow {plan_code.title()} ({billing_cycle})",
                amount_minor=amount_total,
                discount_applied_minor=0,
                currency=str(obj.get("currency") or "gbp").upper(),
                status="paid",
                created_at=now,
            )
        )
        await session.commit()
        _logger.info("[stripe-sub] activated %s (%s) for user %s", plan_code, billing_cycle, user_id)
        return True

    # 2. Recurring Invoice Paid / Failed / Subscription Deleted
    stripe_sub_id = str(obj.get("subscription") or (obj.get("id") if event_type.startswith("customer.subscription") else "") or "")
    stripe_cust_id = str(obj.get("customer") or "")
    if event_type in ("invoice.paid", "invoice.payment_failed", "customer.subscription.deleted") and (
        stripe_sub_id or stripe_cust_id
    ):
        sub = None
        if stripe_sub_id:
            sub = await session.scalar(
                select(CreatorSubscriptionModel).where(
                    CreatorSubscriptionModel.stripe_subscription_id == stripe_sub_id
                )
            )
        if sub is None and stripe_cust_id:
            sub = await session.scalar(
                select(CreatorSubscriptionModel).where(
                    CreatorSubscriptionModel.stripe_customer_id == stripe_cust_id
                )
            )
        if sub is None:
            return False

        if event_type == "invoice.paid":
            sub.status = "active"
            sub.payment_failed_at = None
            sub.grace_period_ends_at = None
            sub.current_period_start = now
            sub.current_period_end = now + timedelta(days=365 if sub.billing_cycle == "yearly" else 30)
            sub.updated_at = now
            session.add(
                SubscriptionBillingEventModel(
                    id=f"sbe-{uuid4().hex[:12]}",
                    user_id=sub.user_id,
                    subscription_id=sub.id,
                    event_type="stripe_invoice_paid",
                    description=f"Stripe renewal paid — Cabmora Flow {sub.plan_code.title()}",
                    amount_minor=int(obj.get("amount_paid") or 0),
                    discount_applied_minor=0,
                    currency=str(obj.get("currency") or "gbp").upper(),
                    status="paid",
                    created_at=now,
                )
            )
            await session.commit()
            return True

        if event_type == "invoice.payment_failed":
            sub.status = "past_due"
            if sub.payment_failed_at is None:
                sub.payment_failed_at = now
                sub.grace_period_ends_at = now + timedelta(days=PAYMENT_FAILURE_GRACE_DAYS)
            sub.updated_at = now
            session.add(
                SubscriptionBillingEventModel(
                    id=f"sbe-{uuid4().hex[:12]}",
                    user_id=sub.user_id,
                    subscription_id=sub.id,
                    event_type="stripe_payment_failed",
                    description=f"Stripe renewal failed — {PAYMENT_FAILURE_GRACE_DAYS}-day recovery window started",
                    amount_minor=int(obj.get("amount_due") or 0),
                    discount_applied_minor=0,
                    currency=str(obj.get("currency") or "gbp").upper(),
                    status="failed",
                    created_at=now,
                )
            )
            await session.commit()
            return True

        if event_type == "customer.subscription.deleted":
            sub.status = "canceled"
            sub.canceled_at = now
            sub.cancel_at_period_end = False
            sub.updated_at = now
            await session.commit()
            return True

    return False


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
