from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from typing import Annotated, Any, Literal
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import delete, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CurrentActiveUserDep,
    IssueInvoiceDep,
    OptionalStorageDep,
    OptionalUserDep,
    get_create_project_task,
    get_creator_briefing,
    get_delete_project_task,
    get_email_sender,
    get_list_my_calls,
    get_list_project_calls,
    get_list_project_tasks,
    get_manage_shares,
    get_request_project_call,
    get_respond_to_project_call,
    get_update_project_task,
)
from app.application.use_cases.sharing.manage_shares import ManageGalleryShares
from app.infrastructure.models.asset import AssetModel
from app.infrastructure.media.video_transcoder import (
    ffmpeg_available,
    is_video_filename,
    transcode_bytes_to_web_mp4,
)
from app.domain.services.media_storage import MediaStorage
from app.core.config import get_settings
from app.domain.entities.user import UserRole
from app.infrastructure.database import get_session
from app.infrastructure.models.collaboration import (
    AiConversationModel,
    AiMessageModel,
    CommunityAutoFollowModel,
    CommunityCollaborationModel,
    CommunityCommentModel,
    CommunityFollowerModel,
    CommunityPostModel,
    CreatorReferralModel,
    DirectMessageModel,
    MessageAutoReplySettingModel,
    ProjectSettingsModel,
    StudioTeamMemberModel,
)
from app.infrastructure.models.creator_studio import (
    CreatorStudioModel,
    PortfolioItemModel,
)
from app.infrastructure.models.enquiry import EnquiryModel
from app.application.services.ai_assistant import (
    answer_user_question,
    generate_project_message_auto_reply,
    load_user_database_context,
    share_invoice_with_client,
)
from app.application.services.entitlements import (
    record_usage_event,
    require_feature,
    require_staff_seat_capacity,
    resolve_entitlements,
)
from app.infrastructure.models.project import ProjectMemberModel, ProjectModel
from app.infrastructure.models.user import UserModel
from app.api.schemas.collaboration import (
    AiConversationCreateRequest,
    AiConversationDetailDto,
    AiConversationSummaryDto,
    AiGeneratedInvoiceDto,
    AiGenerateInvoiceRequest,
    AiInvoiceLineItemDto,
    AiMessageDto,
    AiVisualAttachmentDto,
    BriefingActionItemResponse,
    BriefingChatRequest,
    BriefingChatResponse,
    CallCreateRequest,
    CallRespondRequest,
    CallResponse,
    ClientBriefingResponse,
    CommunityCollaborationCreateRequest,
    CommunityCollaborationRequestDto,
    CommunityCollaborationRespondRequest,
    CommunityCommentDto,
    CommunityCommentRequest,
    CommunityCreatorPortfolioItemDto,
    CommunityCreatorProfileResponse,
    CommunityFeedResponse,
    CommunityFollowerDto,
    CommunityFollowersResponse,
    CommunityMediaUploadResponse,
    CommunityPostArchiveRequest,
    CommunityPostDto,
    CommunityPostUpdateRequest,
    CommunityShareCompletedJobRequest,
    CreatorBriefingResponse,
    CreatorReferralEntryDto,
    CreatorReferralInviteRequest,
    CreatorReferralSummaryDto,
    DirectMessageItemDto,
    DirectMessageSendRequest,
    DirectMessageThreadDto,
    DistanceCalculateRequest,
    DistanceCalculateResponse,
    MessageAutoReplySettingDto,
    MessageAutoReplyUpdateRequest,
    GalleryDesignDto,
    GalleryDesignUpdateRequest,
    NewClientNotificationDto,
    NextProjectWeatherDto,
    PendingClientMessageDto,
    ProjectLogisticsResponse,
    ProjectSettingsDto,
    ProjectSettingsUpdateRequest,
    ProjectTeamAssignmentDto,
    ProjectTeamAssignmentsUpdateRequest,
    ScreenSecurityStatusResponse,
    ScreenSecurityViolationRequest,
    SendGalleryToClientRequest,
    SendGalleryToClientResponse,
    StudioTeamMemberCreateRequest,
    StudioTeamMemberCreateResponse,
    StudioTeamMemberDto,
    StudioTeamMemberUpdateRequest,
    TaskCreateRequest,
    TaskResponse,
    TaskUpdateRequest,
    WeatherDaySlotDto,
)
from app.application.use_cases.collaboration.workspace import (
    CreateProjectTask,
    DeleteProjectTask,
    EnrichedCall,
    GetCreatorBriefing,
    ListMyCalls,
    ListProjectCalls,
    ListProjectTasks,
    RequestProjectCall,
    RespondToProjectCall,
    UpdateProjectTask,
)
from app.domain.entities.collaboration import ProjectTask

router = APIRouter(tags=["collaboration"])

_AI_GENERATED_INVOICES: dict[str, list[AiGeneratedInvoiceDto]] = {}
_SECURITY_SESSIONS: dict[str, ScreenSecurityStatusResponse] = {}
_WEATHER_CACHE: dict[str, tuple[datetime, dict]] = {}

_CITY_COORDS: dict[str, tuple[float, float]] = {
    "manchester": (53.4808, -2.2426),
    "london": (51.5074, -0.1278),
    "birmingham": (52.4862, -1.8904),
    "leeds": (53.8008, -1.5491),
    "liverpool": (53.4084, -2.9916),
    "edinburgh": (55.9533, -3.1883),
    "paris": (48.8566, 2.3522),
    "lagos": (6.5244, 3.3792),
    "abuja": (9.0765, 7.3986),
    "accra": (5.6037, -0.1870),
    "dubai": (25.2048, 55.2708),
    "new york": (40.7128, -74.0060),
    "los angeles": (34.0522, -118.2437),
    "tuscany": (43.7711, 11.2486),
    "como": (45.8081, 9.0852),
    "amalfi": (40.6333, 14.6029),
    "rome": (41.9028, 12.4964),
    "milan": (45.4642, 9.1900),
    "dublin": (53.3498, -6.2603),
}

_WMO_CONDITION: dict[int, str] = {
    0: "Clear Sky",
    1: "Mainly Clear",
    2: "Partly Cloudy",
    3: "Overcast",
    45: "Misty Fog",
    48: "Rime Fog",
    51: "Light Drizzle",
    53: "Drizzle",
    61: "Light Rain",
    63: "Moderate Rain",
    65: "Heavy Rain",
    80: "Rain Showers",
    95: "Thunderstorm",
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 1)


def _format_travel_time(km: float) -> str:
    if km <= 0.5:
        return "Local studio"
    if km <= 250:
        mins = max(10, round((km / 52.0) * 60))
        if mins < 60:
            return f"{mins} mins drive"
        return f"{mins // 60}h {mins % 60:02d}m drive"
    flight_mins = max(60, round((km / 720.0) * 60) + 45)
    return f"~{flight_mins // 60}h {flight_mins % 60:02d}m travel"


async def _resolve_location_and_weather(location: str) -> dict:
    key = location.strip().lower()
    if not key:
        return {}
    cached = _WEATHER_CACHE.get(key)
    now = datetime.now(timezone.utc)
    if cached and (now - cached[0]).total_seconds() < 900:
        return cached[1]

    lat, lon = None, None
    for city, coords in _CITY_COORDS.items():
        if city in key:
            lat, lon = coords
            break

    # Attempt real geocoding + live Open-Meteo weather (fast 2.5s timeout, graceful fallback if offline)
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            if lat is None or lon is None:
                query = location.split(",")[0].strip()
                geo = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": query, "count": 1, "language": "en", "format": "json"},
                )
                if geo.status_code == 200:
                    results = geo.json().get("results") or []
                    if results:
                        lat = float(results[0]["latitude"])
                        lon = float(results[0]["longitude"])

            if lat is not None and lon is not None:
                w = await client.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                        "hourly": "temperature_2m,precipitation_probability,wind_speed_10m",
                        "forecast_days": 1,
                    },
                )
                if w.status_code == 200:
                    data = w.json()
                    cur = data.get("current") or {}
                    temp_c = round(float(cur.get("temperature_2m", 18)))
                    humidity = round(float(cur.get("relative_humidity_2m", 55)))
                    wind_kmh = round(float(cur.get("wind_speed_10m", 11)))
                    code = int(cur.get("weather_code", 1))
                    condition = _WMO_CONDITION.get(code, "Partly Cloudy")
                    result = {
                        "lat": lat,
                        "lon": lon,
                        "temp_c": temp_c,
                        "humidity": humidity,
                        "wind_kmh": wind_kmh,
                        "condition": condition,
                    }
                    _WEATHER_CACHE[key] = (now, result)
                    return result
    except Exception:
        pass

    # Deterministic fallback when offline or unknown venue name
    digest = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16)
    fallback_lat = lat if lat is not None else 53.4808 + ((digest % 200) - 100) / 1000.0
    fallback_lon = lon if lon is not None else -2.2426 + (((digest >> 8) % 200) - 100) / 1000.0
    result = {
        "lat": fallback_lat,
        "lon": fallback_lon,
        "temp_c": 16 + (digest % 11),
        "humidity": 48 + (digest % 25),
        "wind_kmh": 7 + (digest % 12),
        "condition": ["Clear Sky", "Golden Clear", "Partly Cloudy", "Soft Overcast"][digest % 4],
    }
    _WEATHER_CACHE[key] = (now, result)
    return result


async def _build_project_logistics(
    project: ProjectModel,
    client_name: str = "Studio Client",
    studio_base: str = "Manchester, UK",
) -> ProjectLogisticsResponse:
    now = datetime.now(timezone.utc)
    target_date = project.deadline or project.event_date
    deadline_iso: str | None = None
    event_date_iso: str | None = (
        datetime.combine(project.event_date, datetime.min.time(), tzinfo=timezone.utc).isoformat()
        if project.event_date
        else None
    )
    hours_remaining: float | None = None
    days_until_shoot: int | None = None
    deadline_level: str = "none"
    deadline_warning = ""

    if project.event_date:
        days_until_shoot = (project.event_date - now.date()).days

    if target_date:
        target_dt = datetime.combine(target_date, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
        deadline_iso = target_dt.isoformat()
        hours_remaining = round((target_dt - now).total_seconds() / 3600.0, 2)
        if project.stage in ("delivered", "closed"):
            deadline_level = "completed"
            deadline_warning = f"Completed — target was {target_date.strftime('%b %d, %Y')}"
        elif hours_remaining <= 0:
            deadline_level = "critical"
            deadline_warning = f"OVERDUE: Timeline deadline passed on {target_date.strftime('%b %d, %Y')}"
        elif hours_remaining <= 72:
            deadline_level = "critical"
            deadline_warning = f"URGENT DEADLINE: Due {target_date.strftime('%b %d, %Y')} ({int(hours_remaining)}h remaining)"
        elif hours_remaining <= 168:
            deadline_level = "warning"
            deadline_warning = f"Upcoming deadline: {target_date.strftime('%b %d, %Y')} ({int(hours_remaining // 24)}d left)"
        else:
            deadline_level = "on_track"
            deadline_warning = f"On track for {target_date.strftime('%b %d, %Y')}"

    loc = (project.location or "").strip()
    weather_dto: NextProjectWeatherDto | None = None
    distance_km = 0.0
    travel_time = "Location TBD"

    if loc:
        base_lat, base_lon = _CITY_COORDS["manchester"]
        for city, coords in _CITY_COORDS.items():
            if city in studio_base.lower():
                base_lat, base_lon = coords
                break
        w = await _resolve_location_and_weather(loc)
        if w:
            distance_km = _haversine_km(base_lat, base_lon, w["lat"], w["lon"])
            travel_time = _format_travel_time(distance_km)
            temp_c = int(w["temp_c"])
            temp_f = round(temp_c * 9 / 5 + 32)
            wind_kmh = int(w["wind_kmh"])
            drone_status = (
                "Optimal for Aerials"
                if wind_kmh <= 18
                else "Caution — Gusty"
                if wind_kmh <= 30
                else "High Wind — Ground Drone"
            )
            weather_dto = NextProjectWeatherDto(
                project_id=project.id,
                project_title=project.title,
                client_name=client_name,
                location=loc,
                shoot_date=project.event_date.strftime("%b %d, %Y") if project.event_date else "Date TBD",
                days_until_shoot=days_until_shoot if days_until_shoot is not None else 0,
                temp_c=temp_c,
                temp_f=temp_f,
                condition=str(w["condition"]),
                humidity=int(w["humidity"]),
                wind_kmh=wind_kmh,
                wind_direction="NW",
                drone_status=drone_status,
                uv_index="4 (Moderate)",
                golden_hour="17:40 – 18:35",
                blue_hour="18:35 – 19:05",
                ai_lighting_note=f"{temp_c}°C {w['condition']} in {loc} with {wind_kmh} km/h wind ({drone_status}).",
                location_image="",
                hourly_slots=[
                    WeatherDaySlotDto(label="12:00 Prep", temp_c=temp_c + 1, condition=str(w["condition"]), wind_kmh=wind_kmh, precip_chance=10),
                    WeatherDaySlotDto(label="15:00 Main", temp_c=temp_c, condition=str(w["condition"]), wind_kmh=wind_kmh, precip_chance=10),
                    WeatherDaySlotDto(label="17:45 Golden Hr", temp_c=max(5, temp_c - 2), condition=str(w["condition"]), wind_kmh=max(3, wind_kmh - 2), precip_chance=5),
                ],
            )

    return ProjectLogisticsResponse(
        project_id=project.id,
        project_title=project.title,
        location=loc or "Location TBD",
        studio_base=studio_base,
        venue_distance_km=distance_km,
        venue_travel_time=travel_time,
        event_date_iso=event_date_iso,
        deadline_iso=deadline_iso,
        hours_remaining=hours_remaining,
        days_until_shoot=days_until_shoot,
        deadline_level=deadline_level,  # type: ignore[arg-type]
        deadline_warning=deadline_warning,
        weather=weather_dto,
    )


async def _scoped_project_ids_for_actor(
    session: AsyncSession, actor: Any
) -> list[str] | None:
    """Return list of project IDs visible to `actor`, or None for ADMIN (all)."""
    uid = str(actor.id)
    if actor.role is UserRole.ADMIN:
        return None
    if actor.role is UserRole.CUSTOMER:
        return list(
            await session.scalars(
                select(ProjectModel.id).where(ProjectModel.customer_id == uid)
            )
        )
    member_ids = list(
        await session.scalars(
            select(ProjectMemberModel.project_id).where(ProjectMemberModel.user_id == uid)
        )
    )
    if actor.role is UserRole.COORDINATOR:
        return member_ids
    conds = [ProjectModel.creator_id == uid]
    if member_ids:
        conds.append(ProjectModel.id.in_(member_ids))
    return list(await session.scalars(select(ProjectModel.id).where(or_(*conds))))


async def _assert_project_access(
    session: AsyncSession,
    actor: Any,
    project_id: str,
    *,
    require_manage: bool = False,
) -> ProjectModel:
    """Enforce strict multi-tenant project isolation across creators, coordinators, and clients."""
    proj = await session.get(ProjectModel, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if actor.role is UserRole.ADMIN:
        return proj
    uid = str(actor.id)
    if actor.role is UserRole.CUSTOMER:
        if require_manage or proj.customer_id != uid:
            raise HTTPException(status_code=403, detail="You do not have access to this project.")
        return proj
    if proj.creator_id == uid:
        return proj
    is_member = await session.scalar(
        select(ProjectMemberModel.project_id).where(
            ProjectMemberModel.project_id == project_id,
            ProjectMemberModel.user_id == uid,
        )
    )
    if is_member is not None:
        return proj
    raise HTTPException(status_code=403, detail="You do not have access to this project.")


async def _load_live_new_clients(
    session: AsyncSession, actor: Any | None = None, project_ids: list[str] | None = None
) -> list[NewClientNotificationDto]:
    stmt = select(EnquiryModel).order_by(desc(EnquiryModel.created_at)).limit(5)
    if actor is not None and actor.role is UserRole.CREATOR:
        conds = [EnquiryModel.assigned_to == str(actor.id)]
        if project_ids:
            conds.append(EnquiryModel.converted_project_id.in_(project_ids))
        stmt = (
            select(EnquiryModel)
            .where(or_(*conds))
            .order_by(desc(EnquiryModel.created_at))
            .limit(5)
        )
    elif actor is not None and actor.role is UserRole.CUSTOMER:
        return []
    rows = list(await session.scalars(stmt))
    items: list[NewClientNotificationDto] = []
    for row in rows:
        full_name = f"{row.first_name} {row.last_name}".strip() or row.email
        items.append(
            NewClientNotificationDto(
                id=row.id,
                client_name=full_name,
                client_email=row.email,
                avatar="",
                project_title=f"{full_name} — {row.event_type}",
                project_type=row.event_type or "Enquiry",
                location="",
                shoot_date=row.event_date.strftime("%b %d, %Y") if row.event_date else "TBD",
                package_amount=int((row.budget_min_minor or 0) // 100),
                status=row.status.replace("_", " ").title(),
                received_at=row.created_at.strftime("%b %d, %H:%M"),
                notes=row.message[:240],
            )
        )
    return items


async def _load_live_pending_messages(
    session: AsyncSession, actor: Any | None = None, project_ids: list[str] | None = None
) -> list[PendingClientMessageDto]:
    if actor is not None and actor.role is not UserRole.ADMIN:
        if not project_ids:
            return []
        stmt = (
            select(DirectMessageModel)
            .where(
                DirectMessageModel.sender_role == "customer",
                DirectMessageModel.read_by_creator.is_(False),
                DirectMessageModel.project_id.in_(project_ids),
            )
            .order_by(desc(DirectMessageModel.created_at))
            .limit(10)
        )
    else:
        stmt = (
            select(DirectMessageModel)
            .where(
                DirectMessageModel.sender_role == "customer",
                DirectMessageModel.read_by_creator.is_(False),
            )
            .order_by(desc(DirectMessageModel.created_at))
            .limit(10)
        )
    rows = list(await session.scalars(stmt))
    return [
        PendingClientMessageDto(
            id=row.id,
            client_name=row.sender_name or row.customer_name or "Client",
            client_email=row.customer_email,
            client_avatar="",
            project_id=row.project_id,
            project_title=row.project_title or "Project Conversation",
            preview=row.body[:200],
            received_at=_format_relative_time(row.created_at),
            unread=not row.read_by_creator,
            category="Client Message",
        )
        for row in rows
    ]


async def _load_live_referrals(
    session: AsyncSession, creator_id: str, first_name: str | None = None
) -> CreatorReferralSummaryDto:
    rows = list(
        await session.scalars(
            select(CreatorReferralModel)
            .where(CreatorReferralModel.creator_id == creator_id)
            .order_by(desc(CreatorReferralModel.created_at))
        )
    )
    entries = [
        CreatorReferralEntryDto(
            id=r.id,
            referred_name=r.referred_name,
            referred_email=r.referred_email,
            role="client" if r.role == "client" else "creator",
            status=r.status,
            date=r.created_at.strftime("%b %d, %Y"),
            reward_amount=r.reward_amount,
            bonus_storage_gb=r.bonus_storage_gb,
        )
        for r in rows
    ]
    prefix = (first_name or "STUDIO").upper().replace(" ", "")[:8]
    code = f"{prefix}-CABMORA-VIP"
    total_earnings = sum(r.reward_amount for r in entries)
    pending_payouts = sum(r.reward_amount for r in entries if r.status != "Reward Paid")
    bonus_storage = sum(r.bonus_storage_gb for r in entries)
    base_url = get_settings().public_base_url.rstrip("/")
    return CreatorReferralSummaryDto(
        referral_code=code,
        referral_link=f"{base_url}/flow/apply?ref={code}",
        tier="Gold Studio Ambassador" if len(entries) >= 3 else "Studio Ambassador",
        next_tier="Platinum Partner (0% Platform Fee)",
        tier_progress_percent=min(100, len(entries) * 20),
        total_earnings=total_earnings,
        pending_payouts=pending_payouts,
        bonus_storage_gb=bonus_storage,
        conversion_rate=100 if entries else 0,
        referrals=entries,
    )


def _generate_ai_invoice(
    req: AiGenerateInvoiceRequest, creator_id: str
) -> AiGeneratedInvoiceDto:
    existing = _AI_GENERATED_INVOICES.setdefault(creator_id, [])
    next_num = 43 + len(existing)
    inv_id = f"INV-2025-0{next_num}"
    base_amt = round(req.amount * 0.7)
    post_amt = req.amount - base_amt
    items = [
        AiInvoiceLineItemDto(
            id=f"li-{next_num}-1",
            description=req.custom_description
            or f"{req.project_title} — Lead Photography & 4K Cinema Coverage",
            quantity=1,
            unit_price=base_amt,
        ),
        AiInvoiceLineItemDto(
            id=f"li-{next_num}-2",
            description="Master Color Grading, High-Res Proofing Vault & Delivery",
            quantity=1,
            unit_price=post_amt,
        ),
    ]
    if req.include_drone:
        items.append(
            AiInvoiceLineItemDto(
                id=f"li-{next_num}-3",
                description="4K ProRes Aerial Drone Cinematography Add-On",
                quantity=1,
                unit_price=650,
            )
        )
    if req.include_rehearsal:
        items.append(
            AiInvoiceLineItemDto(
                id=f"li-{next_num}-4",
                description="Rehearsal Dinner Coverage (2 Hours)",
                quantity=2,
                unit_price=350,
            )
        )
    subtotal = sum(i.quantity * i.unit_price for i in items)
    now = datetime.now(timezone.utc)
    due = now + timedelta(days=14)
    invoice = AiGeneratedInvoiceDto(
        id=inv_id,
        client=req.client_name,
        client_email=req.client_email,
        project=req.project_title,
        issued=now.strftime("%b %d, %Y"),
        due=due.strftime("%b %d, %Y"),
        amount=subtotal,
        subtotal=subtotal,
        tax_rate=0,
        tax_amount=0,
        status="Outstanding",
        notes=f"AI-Generated Creator Studio Invoice for {req.client_name} ({req.project_title}).",
        generated_by_ai=True,
        line_items=items,
    )
    existing.insert(0, invoice)
    return invoice


def _task_resp(t: ProjectTask) -> TaskResponse:
    return TaskResponse(
        id=t.id,
        project_id=t.project_id,
        title=t.title,
        description=t.description,
        status=t.status,
        priority=t.priority,
        due_at=t.due_at,
        assignee_id=t.assignee_id,
        created_by=t.created_by,
        created_at=t.created_at,
    )


def _call_resp(ec: EnrichedCall) -> CallResponse:
    c = ec.call
    return CallResponse(
        id=c.id,
        project_id=c.project_id,
        project_title=ec.project_title,
        requester_id=c.requester_id,
        requester_name=ec.requester_name,
        recipient_id=c.recipient_id,
        recipient_name=ec.recipient_name,
        title=c.title,
        notes=c.notes,
        proposed_at=c.proposed_at,
        duration_minutes=c.duration_minutes,
        status=c.status,
        meeting_room_id=c.meeting_room_id,
        meeting_url=c.meeting_url,
        responded_at=c.responded_at,
        created_at=c.created_at,
    )


@router.get("/projects/{project_id}/tasks", response_model=list[TaskResponse])
async def list_project_tasks(
    project_id: UUID,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ListProjectTasks, Depends(get_list_project_tasks)],
) -> list[TaskResponse]:
    return [_task_resp(t) for t in await use_case.execute(project_id, actor)]


@router.post(
    "/projects/{project_id}/tasks",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_task(
    project_id: UUID,
    body: TaskCreateRequest,
    actor: CurrentActiveUserDep,
    use_case: Annotated[CreateProjectTask, Depends(get_create_project_task)],
) -> TaskResponse:
    task = await use_case.execute(
        project_id,
        actor,
        title=body.title,
        description=body.description,
        priority=body.priority,
        due_at=body.due_at,
        assignee_id=body.assignee_id,
    )
    return _task_resp(task)


@router.patch("/tasks/{task_id}", response_model=TaskResponse)
async def update_project_task(
    task_id: UUID,
    body: TaskUpdateRequest,
    actor: CurrentActiveUserDep,
    use_case: Annotated[UpdateProjectTask, Depends(get_update_project_task)],
) -> TaskResponse:
    task = await use_case.execute(
        task_id,
        actor,
        title=body.title,
        description=body.description,
        status=body.status,
        priority=body.priority,
        due_at=body.due_at,
    )
    return _task_resp(task)


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_task(
    task_id: UUID,
    actor: CurrentActiveUserDep,
    use_case: Annotated[DeleteProjectTask, Depends(get_delete_project_task)],
) -> None:
    await use_case.execute(task_id, actor)


@router.get("/calls", response_model=list[CallResponse])
async def list_my_calls(
    actor: CurrentActiveUserDep,
    use_case: Annotated[ListMyCalls, Depends(get_list_my_calls)],
) -> list[CallResponse]:
    return [_call_resp(ec) for ec in await use_case.execute(actor)]


@router.get("/projects/{project_id}/calls", response_model=list[CallResponse])
async def list_project_calls(
    project_id: UUID,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ListProjectCalls, Depends(get_list_project_calls)],
) -> list[CallResponse]:
    return [_call_resp(ec) for ec in await use_case.execute(project_id, actor)]


@router.post(
    "/projects/{project_id}/calls",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
)
async def request_project_call(
    project_id: UUID,
    body: CallCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    use_case: Annotated[RequestProjectCall, Depends(get_request_project_call)],
) -> CallResponse:
    if actor.role is not UserRole.CUSTOMER:
        await require_feature(session, str(actor.id), "voice_and_video_calls", actor.role)
    ec = await use_case.execute(
        project_id,
        actor,
        title=body.title,
        proposed_at=body.proposed_at,
        duration_minutes=body.duration_minutes,
        notes=body.notes,
    )
    if actor.role is not UserRole.CUSTOMER:
        await record_usage_event(
            session, str(actor.id), "call_created", meta={"project_id": str(project_id)}
        )
    return _call_resp(ec)


@router.post("/calls/{call_id}/respond", response_model=CallResponse)
async def respond_to_project_call(
    call_id: UUID,
    body: CallRespondRequest,
    actor: CurrentActiveUserDep,
    use_case: Annotated[RespondToProjectCall, Depends(get_respond_to_project_call)],
) -> CallResponse:
    ec = await use_case.execute(
        call_id, actor, action=body.action, proposed_at=body.proposed_at
    )
    return _call_resp(ec)


@router.post("/projects/calculate-distance", response_model=DistanceCalculateResponse)
async def calculate_driving_distance(
    body: DistanceCalculateRequest,
    _actor: CurrentActiveUserDep,
) -> DistanceCalculateResponse:
    """Calculate actual driving distance & travel time between two manually entered locations.

    Uses OpenStreetMap Nominatim for geocoding + OSRM public driving route engine for actual
    road distance, with a clean Haversine road-factor fallback if external routing is unavailable.
    """
    from urllib.parse import quote_plus

    origin_text = body.origin.strip()
    dest_text = body.destination.strip()

    async def _geocode(query: str) -> tuple[float, float, str] | None:
        try:
            async with httpx.AsyncClient(
                timeout=6.0,
                headers={"User-Agent": "CabmoraFlow/1.0 (cabmoramedia@gmail.com)"},
            ) as client:
                resp = await client.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={"q": query, "format": "json", "limit": 1},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and data:
                        return (
                            float(data[0]["lat"]),
                            float(data[0]["lon"]),
                            str(data[0].get("display_name") or query),
                        )
        except Exception:
            pass
        # Fallback to built-in city lookup
        low = query.lower()
        for city_name, coords in _CITY_COORDS.items():
            if city_name in low:
                return (coords[0], coords[1], query)
        default_lat, default_lon = _CITY_COORDS["london"]
        return (default_lat, default_lon, query)

    orig_geo = await _geocode(origin_text)
    dest_geo = await _geocode(dest_text)
    assert orig_geo is not None and dest_geo is not None
    lat1, lon1, orig_label = orig_geo
    lat2, lon2, dest_label = dest_geo

    distance_km = 0.0
    duration_minutes = 0
    distance_type: Literal["driving", "estimated"] = "estimated"

    # Try OSRM public driving router for true road distance
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            osrm_url = (
                f"https://router.project-osrm.org/route/v1/driving/"
                f"{lon1},{lat1};{lon2},{lat2}?overview=false"
            )
            resp = await client.get(osrm_url)
            if resp.status_code == 200:
                payload = resp.json()
                routes = payload.get("routes") or []
                if routes:
                    distance_km = round(float(routes[0]["distance"]) / 1000.0, 1)
                    duration_minutes = max(1, round(float(routes[0]["duration"]) / 60.0))
                    distance_type = "driving"
    except Exception:
        pass

    if distance_type != "driving":
        straight_km = _haversine_km(lat1, lon1, lat2, lon2)
        distance_km = round(straight_km * 1.25, 1)
        duration_minutes = max(5, round((distance_km / 62.0) * 60.0))

    distance_miles = round(distance_km * 0.621371, 1)
    hrs, mins = divmod(duration_minutes, 60)
    duration_label = f"{hrs}h {mins}m" if hrs > 0 else f"{mins} min"
    maps_url = (
        f"https://www.google.com/maps/dir/?api=1"
        f"&origin={quote_plus(origin_text)}&destination={quote_plus(dest_text)}&travelmode=driving"
    )
    return DistanceCalculateResponse(
        origin=origin_text,
        destination=dest_text,
        origin_resolved=orig_label,
        destination_resolved=dest_label,
        distance_km=distance_km,
        distance_miles=distance_miles,
        duration_minutes=duration_minutes,
        duration_label=duration_label,
        distance_type=distance_type,
        google_maps_url=maps_url,
    )


@router.get("/projects/{project_id}/logistics", response_model=ProjectLogisticsResponse)
async def get_project_logistics(
    project_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectLogisticsResponse:
    proj = await _assert_project_access(session, actor, project_id)
    client_name = "Studio Client"
    if proj.customer_id:
        cust = await session.get(UserModel, proj.customer_id)
        if cust:
            client_name = f"{cust.first_name} {cust.last_name}".strip() or cust.email
    return await _build_project_logistics(proj, client_name=client_name)


@router.get("/creators/me/briefing", response_model=CreatorBriefingResponse)
async def get_my_briefing(
    actor: CurrentActiveUserDep,
    use_case: Annotated[GetCreatorBriefing, Depends(get_creator_briefing)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorBriefingResponse:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(status_code=403, detail="Creator briefing is only available to studio accounts.")
    b = await use_case.execute(actor)
    scoped_ids = await _scoped_project_ids_for_actor(session, actor)
    new_clients = await _load_live_new_clients(session, actor=actor, project_ids=scoped_ids)
    pending_messages = await _load_live_pending_messages(session, actor=actor, project_ids=scoped_ids)
    referrals = await _load_live_referrals(session, str(actor.id), actor.first_name)

    # Next upcoming real project strictly scoped to this user
    today_utc = datetime.now(timezone.utc).date()
    if scoped_ids is None:
        active_projs = list(
            await session.scalars(
                select(ProjectModel)
                .where(
                    ProjectModel.stage.notin_(["delivered", "closed"]),
                    ProjectModel.event_date.is_not(None),
                    ProjectModel.event_date >= today_utc,
                )
                .order_by(ProjectModel.event_date.asc(), desc(ProjectModel.created_at))
                .limit(1)
            )
        )
    elif scoped_ids:
        active_projs = list(
            await session.scalars(
                select(ProjectModel)
                .where(
                    ProjectModel.id.in_(scoped_ids),
                    ProjectModel.stage.notin_(["delivered", "closed"]),
                    ProjectModel.event_date.is_not(None),
                    ProjectModel.event_date >= today_utc,
                )
                .order_by(ProjectModel.event_date.asc(), desc(ProjectModel.created_at))
                .limit(1)
            )
        )
    else:
        active_projs = []

    next_weather: NextProjectWeatherDto | None = None
    next_summary_tail = ""
    if active_projs:
        next_p = active_projs[0]
        cust_name = "Studio Client"
        if next_p.customer_id:
            c_row = await session.get(UserModel, next_p.customer_id)
            if c_row:
                cust_name = f"{c_row.first_name} {c_row.last_name}".strip() or c_row.email
        logistics = await _build_project_logistics(next_p, client_name=cust_name)
        next_weather = logistics.weather
        if logistics.weather:
            next_summary_tail = (
                f" Next shoot in {logistics.location}: {logistics.weather.temp_c}°C "
                f"{logistics.weather.condition} ({logistics.venue_distance_km} km • {logistics.venue_travel_time})."
            )

    action_items = [
        BriefingActionItemResponse(
            kind=i.kind,
            title=i.title,
            subtitle=i.subtitle,
            project_id=i.project_id,
            project_title=i.project_title,
            url=i.url,
            priority=i.priority,
        )
        for i in b.action_items
    ]

    scoped_project_count = (
        len(scoped_ids) if scoped_ids is not None else b.projects_in_progress
    )
    unread_msgs = len([m for m in pending_messages if m.unread])
    return CreatorBriefingResponse(
        headline=b.headline,
        summary_text=(
            f"{scoped_project_count} active project(s), {len(new_clients)} enquiry lead(s), "
            f"{b.pending_calls_count} pending call request(s), and {unread_msgs} unread client message(s)."
            f"{next_summary_tail}"
        ),
        projects_in_progress=scoped_project_count,
        pending_tasks_count=b.pending_tasks_count,
        revision_requests_count=b.revision_requests_count,
        unread_comments_count=b.unread_comments_count,
        upcoming_deadlines_count=b.upcoming_deadlines_count,
        pending_calls_count=b.pending_calls_count,
        action_items=action_items,
        new_clients=new_clients,
        next_project_weather=next_weather,
        pending_messages=pending_messages,
        referrals_summary=referrals,
    )


def _deserialize_ai_message(row: AiMessageModel) -> AiMessageDto:
    links: list[BriefingActionItemResponse] = []
    gen_inv: AiGeneratedInvoiceDto | None = None
    if row.metadata_json:
        try:
            meta = json.loads(row.metadata_json)
            if isinstance(meta, dict):
                raw_links = meta.get("suggested_links") or []
                links = [BriefingActionItemResponse(**item) for item in raw_links if isinstance(item, dict)]
                raw_inv = meta.get("generated_invoice")
                if isinstance(raw_inv, dict):
                    gen_inv = AiGeneratedInvoiceDto(**raw_inv)
        except Exception:
            pass
    return AiMessageDto(
        id=row.id,
        conversation_id=row.conversation_id,
        sender="ai" if row.sender == "ai" else "user",
        body=row.body,
        suggested_links=links,
        generated_invoice=gen_inv,
        created_at=row.created_at,
    )


def _auto_conversation_title(prompt: str) -> str:
    clean = " ".join(prompt.strip().split())
    if len(clean) <= 58:
        return clean or "New conversation"
    return clean[:55].rstrip() + "…"


async def _run_persisted_ai_chat(
    session: AsyncSession,
    actor: CurrentActiveUserDep,
    body: BriefingChatRequest,
    issue_use_case: IssueInvoiceDep | None = None,
) -> BriefingChatResponse:
    uid = str(actor.id)
    now = datetime.now(timezone.utc)

    conv: AiConversationModel | None = None
    if body.conversation_id:
        candidate = await session.get(AiConversationModel, body.conversation_id)
        if candidate is not None and candidate.user_id == uid:
            conv = candidate

    if conv is None:
        conv = AiConversationModel(
            id=str(uuid4()),
            user_id=uid,
            title=_auto_conversation_title(body.message),
            created_at=now,
            updated_at=now,
        )
        session.add(conv)
        await session.flush()
    elif conv.title in ("", "New conversation"):
        conv.title = _auto_conversation_title(body.message)

    # Load prior messages for multi-turn Claude context & pending draft invoice detection
    prior_rows = list(
        await session.scalars(
            select(AiMessageModel)
            .where(AiMessageModel.conversation_id == conv.id, AiMessageModel.user_id == uid)
            .order_by(AiMessageModel.created_at.asc())
            .limit(40)
        )
    )
    history = [
        {"role": "assistant" if r.sender == "ai" else "user", "content": r.body}
        for r in prior_rows
    ]
    pending_draft_invoice_id: str | None = None
    for r in reversed(prior_rows):
        if r.sender == "ai" and r.metadata_json:
            try:
                meta = json.loads(r.metadata_json)
                inv_meta = meta.get("generated_invoice") if isinstance(meta, dict) else None
                if (
                    isinstance(inv_meta, dict)
                    and inv_meta.get("id")
                    and inv_meta.get("invoice_status") == "draft"
                ):
                    pending_draft_invoice_id = str(inv_meta["id"])
                    break
            except Exception:
                pass

    user_msg = AiMessageModel(
        id=str(uuid4()),
        conversation_id=conv.id,
        user_id=uid,
        sender="user",
        body=body.message.strip(),
        metadata_json=None,
        created_at=now,
    )
    session.add(user_msg)
    await session.flush()

    response = await answer_user_question(
        session,
        actor,
        body.message,
        logistics_builder=_build_project_logistics,
        history=history,
        pending_draft_invoice_id=pending_draft_invoice_id,
        issue_use_case=issue_use_case,
    )

    reply_time = datetime.now(timezone.utc)
    meta_payload: dict[str, Any] = {}
    if response.suggested_links:
        meta_payload["suggested_links"] = [item.model_dump(mode="json") for item in response.suggested_links]
    if response.generated_invoice:
        meta_payload["generated_invoice"] = response.generated_invoice.model_dump(mode="json")

    ai_msg = AiMessageModel(
        id=str(uuid4()),
        conversation_id=conv.id,
        user_id=uid,
        sender="ai",
        body=response.reply,
        metadata_json=json.dumps(meta_payload) if meta_payload else None,
        created_at=reply_time,
    )
    session.add(ai_msg)
    conv.updated_at = reply_time
    await session.commit()

    response.conversation_id = conv.id
    response.conversation_title = conv.title
    return response


@router.get("/ai/conversations", response_model=list[AiConversationSummaryDto])
async def list_ai_conversations(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[AiConversationSummaryDto]:
    """List ONLY the signed-in user's persistent AI chat conversations."""
    uid = str(actor.id)
    convs = list(
        await session.scalars(
            select(AiConversationModel)
            .where(AiConversationModel.user_id == uid)
            .order_by(desc(AiConversationModel.updated_at))
            .limit(60)
        )
    )
    if not convs:
        return []

    conv_ids = [c.id for c in convs]
    counts_rows = (
        await session.execute(
            select(AiMessageModel.conversation_id, func.count(AiMessageModel.id))
            .where(AiMessageModel.conversation_id.in_(conv_ids), AiMessageModel.user_id == uid)
            .group_by(AiMessageModel.conversation_id)
        )
    ).all()
    counts_by_id = {cid: int(cnt) for cid, cnt in counts_rows}

    all_msgs = list(
        await session.scalars(
            select(AiMessageModel)
            .where(AiMessageModel.conversation_id.in_(conv_ids), AiMessageModel.user_id == uid)
            .order_by(desc(AiMessageModel.created_at))
        )
    )
    preview_by_id: dict[str, str] = {}
    for m in all_msgs:
        if m.conversation_id not in preview_by_id:
            preview_by_id[m.conversation_id] = m.body.strip().replace("\n", " ")[:110]

    return [
        AiConversationSummaryDto(
            id=c.id,
            title=c.title,
            preview=preview_by_id.get(c.id, ""),
            message_count=counts_by_id.get(c.id, 0),
            created_at=c.created_at,
            updated_at=c.updated_at,
        )
        for c in convs
    ]


@router.post("/ai/conversations", response_model=AiConversationSummaryDto, status_code=status.HTTP_201_CREATED)
async def create_ai_conversation(
    body: AiConversationCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AiConversationSummaryDto:
    now = datetime.now(timezone.utc)
    conv = AiConversationModel(
        id=str(uuid4()),
        user_id=str(actor.id),
        title=(body.title or "New conversation").strip()[:240] or "New conversation",
        created_at=now,
        updated_at=now,
    )
    session.add(conv)
    await session.commit()
    return AiConversationSummaryDto(
        id=conv.id,
        title=conv.title,
        preview="",
        message_count=0,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
    )


@router.get("/ai/conversations/{conversation_id}", response_model=AiConversationDetailDto)
async def get_ai_conversation(
    conversation_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AiConversationDetailDto:
    uid = str(actor.id)
    conv = await session.get(AiConversationModel, conversation_id)
    if conv is None or conv.user_id != uid:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    rows = list(
        await session.scalars(
            select(AiMessageModel)
            .where(AiMessageModel.conversation_id == conv.id, AiMessageModel.user_id == uid)
            .order_by(AiMessageModel.created_at.asc())
        )
    )
    return AiConversationDetailDto(
        id=conv.id,
        title=conv.title,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        messages=[_deserialize_ai_message(r) for r in rows],
    )


@router.delete("/ai/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ai_conversation(
    conversation_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    uid = str(actor.id)
    conv = await session.get(AiConversationModel, conversation_id)
    if conv is None or conv.user_id != uid:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    await session.execute(
        delete(AiMessageModel).where(
            AiMessageModel.conversation_id == conv.id,
            AiMessageModel.user_id == uid,
        )
    )
    await session.delete(conv)
    await session.commit()


@router.post("/ai/invoices/{invoice_id}/share", response_model=AiGeneratedInvoiceDto)
async def share_ai_invoice_to_client(
    invoice_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    issue_use_case: IssueInvoiceDep,
) -> AiGeneratedInvoiceDto:
    """Issue a draft invoice generated by the AI assistant and share it with the project's client."""
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(status_code=403, detail="Only studio creators or admins can share invoices.")
    try:
        return await share_invoice_with_client(
            session,
            actor,
            invoice_id,
            issue_use_case=issue_use_case,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/creators/me/briefing/chat", response_model=BriefingChatResponse)
async def chat_my_briefing(
    body: BriefingChatRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    issue_use_case: IssueInvoiceDep,
) -> BriefingChatResponse:
    await require_feature(session, str(actor.id), "ai_assistant", actor.role)
    resp = await _run_persisted_ai_chat(session, actor, body, issue_use_case=issue_use_case)
    await record_usage_event(session, str(actor.id), "ai_request")
    return resp


@router.get("/creators/me/invoices/ai", response_model=list[AiGeneratedInvoiceDto])
async def list_ai_generated_invoices(
    actor: CurrentActiveUserDep,
) -> list[AiGeneratedInvoiceDto]:
    return list(_AI_GENERATED_INVOICES.get(str(actor.id), []))


@router.post(
    "/creators/me/invoices/ai-generate",
    response_model=AiGeneratedInvoiceDto,
    status_code=status.HTTP_201_CREATED,
)
async def create_ai_generated_invoice(
    body: AiGenerateInvoiceRequest,
    actor: CurrentActiveUserDep,
) -> AiGeneratedInvoiceDto:
    return _generate_ai_invoice(body, str(actor.id))


@router.get("/creators/me/referrals", response_model=CreatorReferralSummaryDto)
async def get_my_referrals(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorReferralSummaryDto:
    return await _load_live_referrals(session, str(actor.id), actor.first_name)


@router.post(
    "/creators/me/referrals/invite",
    response_model=CreatorReferralSummaryDto,
    status_code=status.HTTP_201_CREATED,
)
async def invite_referral(
    body: CreatorReferralInviteRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorReferralSummaryDto:
    row = CreatorReferralModel(
        id=f"ref-{uuid4().hex[:10]}",
        creator_id=str(actor.id),
        referred_name=body.name.strip(),
        referred_email=body.email.strip(),
        role=body.role,
        status="Invited",
        reward_amount=350 if body.role == "creator" else 250,
        bonus_storage_gb=250,
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    await session.commit()
    return await _load_live_referrals(session, str(actor.id), actor.first_name)


@router.post(
    "/security/screen-violation",
    response_model=ScreenSecurityStatusResponse,
)
async def record_screen_security_violation(
    body: ScreenSecurityViolationRequest,
) -> ScreenSecurityStatusResponse:
    prev = _SECURITY_SESSIONS.get(body.session_token)
    count = (prev.violation_count if prev else 0) + 1
    status_obj = ScreenSecurityStatusResponse(
        session_token=body.session_token,
        locked=True,
        violation_count=count,
        reason=f"Security Shield Triggered ({body.event_type}): {body.details or 'Screen capture or camera snap blocked'}",
        triggered_at=datetime.now(timezone.utc).isoformat(),
    )
    _SECURITY_SESSIONS[body.session_token] = status_obj
    return status_obj


@router.get(
    "/security/camera-trap/{session_token}",
    response_model=ScreenSecurityStatusResponse,
)
async def trigger_optical_qr_camera_trap(
    session_token: str,
) -> ScreenSecurityStatusResponse:
    """Hit automatically when a smartphone camera points at the screen and scans/previews the embedded Optical QR code."""
    prev = _SECURITY_SESSIONS.get(session_token)
    count = (prev.violation_count if prev else 0) + 1
    status_obj = ScreenSecurityStatusResponse(
        session_token=session_token,
        locked=True,
        violation_count=count,
        reason="External Phone Camera Detected via Optical QR Trap — Screen Disabled",
        triggered_at=datetime.now(timezone.utc).isoformat(),
    )
    _SECURITY_SESSIONS[session_token] = status_obj
    return status_obj


@router.get(
    "/security/camera-trap/{session_token}/status",
    response_model=ScreenSecurityStatusResponse,
)
async def get_optical_qr_camera_trap_status(
    session_token: str,
) -> ScreenSecurityStatusResponse:
    return _SECURITY_SESSIONS.get(
        session_token,
        ScreenSecurityStatusResponse(
            session_token=session_token,
            locked=False,
            violation_count=0,
            reason=None,
            triggered_at=None,
        ),
    )


@router.post(
    "/security/camera-trap/{session_token}/reset",
    response_model=ScreenSecurityStatusResponse,
)
async def reset_optical_qr_camera_trap(
    session_token: str,
) -> ScreenSecurityStatusResponse:
    prev = _SECURITY_SESSIONS.get(session_token)
    status_obj = ScreenSecurityStatusResponse(
        session_token=session_token,
        locked=False,
        violation_count=prev.violation_count if prev else 0,
        reason=None,
        triggered_at=None,
    )
    _SECURITY_SESSIONS[session_token] = status_obj
    return status_obj


# ── Client AI Briefing & Client Chatbot Endpoints ─────────────────────────────

@router.get("/clients/me/briefing", response_model=ClientBriefingResponse)
async def get_my_client_briefing(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ClientBriefingResponse:
    first = actor.first_name or "Valued Client"
    ctx = await load_user_database_context(
        session, actor, logistics_builder=_build_project_logistics
    )
    next_proj = ctx.projects[0] if ctx.projects else None
    pending_approvals = sum(1 for p in ctx.projects if p.stage == "in_review")
    photos_ready = sum(p.released_assets for p in ctx.projects)
    upcoming_calls = sum(
        1 for c in ctx.calls if c["status"] in ("pending", "accepted")
    )
    action_items = [
        BriefingActionItemResponse(
            kind="revision" if p.stage == "in_review" else "task",
            title=p.title,
            subtitle=(
                f"Stage: {p.stage.replace('_', ' ').title()}"
                + (f" • Creator: {p.creator_name}" if p.creator_name else "")
                + (f" • {p.location}" if p.location else "")
            ),
            project_id=p.id,
            project_title=p.title,
            url=f"/client/projects/{p.id}",
            priority="high" if p.stage == "in_review" else "normal",
        )
        for p in ctx.projects[:4]
    ]
    next_log = next_proj.logistics if next_proj else None
    weather_bit = (
        f" Forecast for {next_log['location']}: {next_log['weather']['temp_c']}°C {next_log['weather']['condition']}."
        if next_log and next_log.get("weather")
        else ""
    )
    return ClientBriefingResponse(
        headline=f"Welcome back, {first}.",
        summary_text=(
            f"You have {len(ctx.projects)} active project(s), {photos_ready} photo(s) ready"
            + (f", and {pending_approvals} waiting for your review." if pending_approvals else ".")
            + weather_bit
            if ctx.projects
            else "No active projects yet. Send an inquiry to book your next session."
        ),
        active_projects_count=len(ctx.projects),
        photos_ready_count=photos_ready,
        pending_approvals_count=pending_approvals,
        upcoming_calls_count=upcoming_calls,
        next_project_title=next_proj.title if next_proj else "No active project",
        next_project_venue=(next_log["location"] if next_log else (next_proj.location if next_proj else "TBD")),
        venue_distance_km=float(next_log["venue_distance_km"]) if next_log else 0.0,
        venue_travel_time=str(next_log["venue_travel_time"]) if next_log else "",
        deadline_iso=str(next_log["deadline_iso"]) if (next_log and next_log.get("deadline_iso")) else "",
        deadline_warning=str(next_log["deadline_warning"]) if next_log else "",
        action_items=action_items,
    )


@router.post("/clients/me/briefing/chat", response_model=BriefingChatResponse)
async def chat_my_client_briefing(
    body: BriefingChatRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefingChatResponse:
    return await _run_persisted_ai_chat(session, actor, body)


# ── Real-Time Direct Messaging Endpoints (Persisted in Postgres) ────────────


@router.get("/messages/auto-reply", response_model=MessageAutoReplySettingDto)
async def get_message_auto_reply_setting(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MessageAutoReplySettingDto:
    row = await session.get(MessageAutoReplySettingModel, str(actor.id))
    if row is None:
        return MessageAutoReplySettingDto(enabled=False, updated_at=None)
    return MessageAutoReplySettingDto(enabled=bool(row.enabled), updated_at=row.updated_at)


@router.put("/messages/auto-reply", response_model=MessageAutoReplySettingDto)
async def update_message_auto_reply_setting(
    body: MessageAutoReplyUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MessageAutoReplySettingDto:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(
            status_code=403,
            detail="Only creators and studio admins can configure AI auto-reply.",
        )
    if body.enabled:
        await require_feature(session, str(actor.id), "ai_assistant", actor.role)
    now = datetime.now(timezone.utc)
    row = await session.get(MessageAutoReplySettingModel, str(actor.id))
    if row is None:
        row = MessageAutoReplySettingModel(
            user_id=str(actor.id),
            enabled=bool(body.enabled),
            updated_at=now,
        )
        session.add(row)
    else:
        row.enabled = bool(body.enabled)
        row.updated_at = now
    await session.commit()
    return MessageAutoReplySettingDto(enabled=bool(row.enabled), updated_at=row.updated_at)


@router.get("/messages/threads", response_model=list[DirectMessageThreadDto])
async def list_message_threads(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[DirectMessageThreadDto]:
    is_customer = actor.role is UserRole.CUSTOMER
    scoped_ids = await _scoped_project_ids_for_actor(session, actor)
    if scoped_ids is None:
        projects = list(
            await session.scalars(
                select(ProjectModel).order_by(desc(ProjectModel.created_at)).limit(100)
            )
        )
    elif scoped_ids:
        projects = list(
            await session.scalars(
                select(ProjectModel)
                .where(ProjectModel.id.in_(scoped_ids))
                .order_by(desc(ProjectModel.created_at))
            )
        )
    else:
        projects = []

    project_ids = [p.id for p in projects]
    customer_ids = {p.customer_id for p in projects if p.customer_id}
    users_by_id: dict[str, UserModel] = {}
    if customer_ids:
        user_rows = list(
            await session.scalars(select(UserModel).where(UserModel.id.in_(customer_ids)))
        )
        users_by_id = {u.id: u for u in user_rows}

    if is_customer:
        msg_stmt = select(DirectMessageModel).where(
            or_(
                DirectMessageModel.customer_id == str(actor.id),
                DirectMessageModel.project_id.in_(project_ids) if project_ids else False,
            )
        )
    elif actor.role is UserRole.ADMIN:
        msg_stmt = select(DirectMessageModel)
    else:
        msg_stmt = select(DirectMessageModel).where(
            or_(
                DirectMessageModel.sender_id == str(actor.id),
                DirectMessageModel.project_id.in_(project_ids) if project_ids else False,
            )
        )
    msg_rows = list(await session.scalars(msg_stmt.order_by(DirectMessageModel.created_at.asc())))

    msgs_by_project: dict[str, list[DirectMessageModel]] = {}
    for m in msg_rows:
        msgs_by_project.setdefault(m.project_id, []).append(m)

    threads: list[DirectMessageThreadDto] = []
    seen_project_ids: set[str] = set()

    for p in projects:
        seen_project_ids.add(p.id)
        cust = users_by_id.get(p.customer_id) if p.customer_id else None
        p_msgs = msgs_by_project.get(p.id, [])
        unread = sum(
            1
            for m in p_msgs
            if (not m.read_by_customer if is_customer else not m.read_by_creator)
        )
        last = p_msgs[-1] if p_msgs else None
        threads.append(
            DirectMessageThreadDto(
                project_id=p.id,
                project_title=p.title,
                client_id=p.customer_id,
                client_name=f"{cust.first_name} {cust.last_name}".strip() if cust else "Unassigned Client",
                client_email=cust.email if cust else "",
                stage=p.stage,
                unread_count=unread,
                last_message_preview=last.body if last else "Start a conversation about this project.",
                last_message_at=last.created_at.isoformat() if last else p.created_at.isoformat(),
                messages=[
                    DirectMessageItemDto(
                        id=m.id,
                        project_id=m.project_id,
                        sender_id=m.sender_id,
                        sender_role=m.sender_role if m.sender_role in ("customer", "creator", "admin") else "customer",
                        sender_name=m.sender_name,
                        body=m.body,
                        attachment_url=m.attachment_url,
                        created_at=m.created_at.isoformat(),
                    )
                    for m in p_msgs
                ],
            )
        )

    # Include any message threads not linked to a listed project (e.g., general studio chats)
    for pid, p_msgs in msgs_by_project.items():
        if pid in seen_project_ids or not p_msgs:
            continue
        first_m = p_msgs[0]
        last = p_msgs[-1]
        unread = sum(
            1
            for m in p_msgs
            if (not m.read_by_customer if is_customer else not m.read_by_creator)
        )
        threads.append(
            DirectMessageThreadDto(
                project_id=pid,
                project_title=first_m.project_title or "Direct Conversation",
                client_id=first_m.customer_id,
                client_name=first_m.customer_name or "Client",
                client_email=first_m.customer_email,
                stage="booked",
                unread_count=unread,
                last_message_preview=last.body,
                last_message_at=last.created_at.isoformat(),
                messages=[
                    DirectMessageItemDto(
                        id=m.id,
                        project_id=m.project_id,
                        sender_id=m.sender_id,
                        sender_role=m.sender_role if m.sender_role in ("customer", "creator", "admin") else "customer",
                        sender_name=m.sender_name,
                        body=m.body,
                        attachment_url=m.attachment_url,
                        created_at=m.created_at.isoformat(),
                    )
                    for m in p_msgs
                ],
            )
        )

    threads.sort(key=lambda t: t.last_message_at or "", reverse=True)
    return threads


@router.post(
    "/messages/threads/{project_id}",
    response_model=DirectMessageItemDto,
    status_code=status.HTTP_201_CREATED,
)
async def send_direct_message(
    project_id: str,
    body: DirectMessageSendRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DirectMessageItemDto:
    proj = await _assert_project_access(session, actor, project_id)

    customer_id: str | None = proj.customer_id if proj else (str(actor.id) if actor.role is UserRole.CUSTOMER else None)
    customer_name = ""
    customer_email = ""
    if customer_id:
        cust = await session.get(UserModel, customer_id)
        if cust:
            customer_name = f"{cust.first_name} {cust.last_name}".strip()
            customer_email = cust.email

    now = datetime.now(timezone.utc)
    sender_role = actor.role.value if actor.role.value in ("customer", "creator", "admin") else "creator"
    msg = DirectMessageModel(
        id=f"dm-{uuid4().hex[:12]}",
        project_id=project_id,
        project_title=proj.title if proj else "Studio Conversation",
        customer_id=customer_id,
        customer_name=customer_name or actor.full_name,
        customer_email=customer_email or actor.email,
        sender_id=str(actor.id),
        sender_role=sender_role,
        sender_name=actor.full_name or actor.email,
        body=body.body.strip(),
        attachment_url=body.attachment_url,
        read_by_creator=sender_role != "customer",
        read_by_customer=sender_role == "customer",
        created_at=now,
    )
    session.add(msg)
    await session.commit()

    # If a customer sent a real message (not a call log) and the project's creator
    # enabled AI Auto-Reply, have Claude reply immediately on behalf of the creator
    # using ONLY this project's live status and database context.
    body_lower = body.body.strip().lower()
    is_call_system_log = body_lower.startswith(("started a live ", "ended audio call", "ended video call"))
    if sender_role == "customer" and proj is not None and not is_call_system_log:
        owner_id = proj.creator_id
        auto_row = (
            await session.get(MessageAutoReplySettingModel, owner_id)
            if owner_id
            else None
        )

        if auto_row is not None and auto_row.enabled and owner_id:
            try:
                creator_user = await session.get(UserModel, owner_id)
                ai_reply_text = await generate_project_message_auto_reply(
                    session,
                    project=proj,
                    creator=creator_user,
                    customer_name=customer_name or actor.full_name,
                    incoming_message=body.body.strip(),
                    logistics_builder=_build_project_logistics,
                )
                creator_display = (
                    f"{creator_user.first_name} {creator_user.last_name}".strip()
                    if creator_user
                    else "Cabmora Studio"
                )
                ai_msg = DirectMessageModel(
                    id=f"dm-{uuid4().hex[:12]}",
                    project_id=project_id,
                    project_title=proj.title,
                    customer_id=customer_id,
                    customer_name=customer_name or actor.full_name,
                    customer_email=customer_email or actor.email,
                    sender_id=owner_id,
                    sender_role="creator",
                    sender_name=f"{creator_display} (AI Assistant)",
                    body=ai_reply_text,
                    attachment_url=None,
                    # Keep creator's unread indicator on the customer's original message;
                    # mark AI's own reply read by creator and unread by customer.
                    read_by_creator=True,
                    read_by_customer=False,
                    created_at=datetime.now(timezone.utc) + timedelta(milliseconds=150),
                )
                session.add(ai_msg)
                await session.commit()
            except Exception:
                # Never block or fail the customer's sent message if AI reply fails
                await session.rollback()

    # Notify the other party directly (creator personal email <-> client personal email)
    try:
        base_url = get_settings().public_base_url.rstrip("/")
        if sender_role == "customer":
            if proj is not None and proj.creator_id:
                creator_row = await session.get(UserModel, proj.creator_id)
                if creator_row and creator_row.email:
                    await get_email_sender().send_project_message(
                        to=creator_row.email,
                        recipient_first_name=creator_row.first_name or "there",
                        from_name=msg.sender_name,
                        project_title=msg.project_title or "Project",
                        body=msg.body,
                        url=f"{base_url}/messages?project={project_id}",
                        about_a_photograph=False,
                        reply_to=customer_email or actor.email,
                    )
        else:
            if customer_email:
                await get_email_sender().send_project_message(
                    to=customer_email,
                    recipient_first_name=(customer_name.split()[0] if customer_name else "there"),
                    from_name=msg.sender_name,
                    project_title=msg.project_title or "Project",
                    body=msg.body,
                    url=f"{base_url}/client/messages",
                    about_a_photograph=False,
                    reply_to=actor.email,
                )
    except Exception:
        pass

    return DirectMessageItemDto(
        id=msg.id,
        project_id=msg.project_id,
        sender_id=msg.sender_id,
        sender_role=sender_role,  # type: ignore[arg-type]
        sender_name=msg.sender_name,
        body=msg.body,
        attachment_url=msg.attachment_url,
        created_at=msg.created_at.isoformat(),
    )


@router.post("/messages/threads/{project_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_thread_read(
    project_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _assert_project_access(session, actor, project_id)
    rows = list(
        await session.scalars(
            select(DirectMessageModel).where(DirectMessageModel.project_id == project_id)
        )
    )
    is_customer = actor.role is UserRole.CUSTOMER
    for m in rows:
        if is_customer:
            m.read_by_customer = True
        else:
            m.read_by_creator = True
    await session.commit()


# ── Community Endpoints (Persisted in Postgres) ─────────────────────────────


def _format_relative_time(dt: datetime | None, fallback: str = "Just now") -> str:
    """Compute an accurate live relative timestamp from a UTC datetime."""
    if dt is None:
        return fallback
    ts = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    delta_secs = max(0, int((now - ts).total_seconds()))
    if delta_secs < 45:
        return "Just now"
    mins = delta_secs // 60
    if mins < 60:
        return "1 minute ago" if mins == 1 else f"{mins} minutes ago"
    hours = mins // 60
    if hours < 24:
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    days = (now.date() - ts.date()).days
    if days <= 1:
        return "Yesterday"
    if days < 7:
        return f"{days} days ago"
    return ts.strftime("%-d %b %Y")


def _to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    ts = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return ts.isoformat()


async def _resolve_avatar(avatar_key: str | None, storage: MediaStorage | None) -> str:
    if not avatar_key or storage is None:
        return ""
    try:
        if await storage.exists(key=avatar_key) is None:
            return ""
        return await storage.presign_download(key=avatar_key, expires_in=14400)
    except Exception:
        return ""


_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".ogg", ".ogv", ".mkv", ".avi", ".3gp"}
_NON_WEB_IMAGE_EXTS = {".heic", ".heif", ".cr2", ".nef", ".arw", ".dng", ".raw", ".tif", ".tiff"}


def _extract_ext_from_key_or_frag(key: str, frag: str) -> str:
    if frag:
        m = re.search(r"ext=(\.?[a-z0-9]+)", frag.lower())
        if m:
            raw_ext = m.group(1)
            return raw_ext if raw_ext.startswith(".") else f".{raw_ext}"
    lower = key.lower()
    if "." in lower.rsplit("/", 1)[-1]:
        return "." + lower.rsplit(".", 1)[-1]
    return ""


def _inline_content_type_for_ext(ext: str) -> str | None:
    ext = (ext or "").lower()
    if ext in {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp"}:
        return "video/mp4"
    if ext == ".webm":
        return "video/webm"
    if ext in {".ogg", ".ogv"}:
        return "video/ogg"
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    return None


def _extract_storage_key_from_legacy_url(raw: str) -> tuple[str | None, str]:
    """Extract (storage_key, fragment) from `storage://...` or legacy `/api/v1/media/...` URLs."""
    item = (raw or "").strip()
    if not item:
        return None, ""
    if item.startswith("storage://"):
        key_with_frag = item[len("storage://") :]
        key, _, frag = key_with_frag.partition("#")
        return (key.strip() or None), frag.strip()
    # Recover expired or legacy presigned local-media links so they re-sign cleanly
    marker = "/api/v1/media/"
    idx = item.find(marker)
    if idx != -1:
        after = item[idx + len(marker) :]
        before_frag, _, frag = after.partition("#")
        path_only, _, _ = before_frag.partition("?")
        decoded = unquote(path_only).strip("/")
        if decoded:
            return decoded, frag.strip()
    return None, ""


async def _ensure_web_playable_video_key(
    key: str,
    ext: str,
    storage: MediaStorage,
) -> tuple[str, str]:
    """Ensure non-MP4 or legacy community/asset videos resolve to a web-playable H.264 MP4."""
    lower_ext = (ext or "").lower()
    if lower_ext not in _VIDEO_EXTS or lower_ext == ".webm":
        return key, lower_ext

    # Already a transcoded web sibling
    if key.endswith(".web.mp4"):
        return key, ".mp4"

    # For non-MP4 containers (.mov, .mkv, .avi, .3gp, .m4v), prefer or lazily build a `.web.mp4` sibling
    if lower_ext != ".mp4":
        web_key = f"{key}.web.mp4"
        if await storage.exists(key=web_key) is not None:
            return web_key, ".mp4"
        if ffmpeg_available():
            try:
                size = await storage.exists(key=key)
                if size is not None and 0 < size <= 150 * 1024 * 1024:
                    raw_bytes = await storage.read(key=key)
                    mp4_bytes = await transcode_bytes_to_web_mp4(
                        raw_bytes,
                        source_filename=f"video{lower_ext}",
                        timeout_seconds=90,
                    )
                    if mp4_bytes:
                        await storage.write(
                            key=web_key,
                            data=mp4_bytes,
                            content_type="video/mp4",
                        )
                        return web_key, ".mp4"
            except Exception:
                pass
    return key, lower_ext


async def _resolve_stored_media_urls(
    raw_urls: list[str],
    storage: MediaStorage | None,
    session: AsyncSession | None = None,
) -> list[str]:
    """Re-presign persistent `storage://...` & legacy media refs so community photos/videos always load."""
    # Pre-fetch any derived `preview` renditions for `assets/.../<hash>` references
    preview_by_orig_hash: dict[str, tuple[str, str]] = {}
    if session is not None and storage is not None:
        asset_hashes: set[str] = set()
        for raw in raw_urls:
            key, _ = _extract_storage_key_from_legacy_url(raw)
            if key and key.startswith("assets/"):
                parts = key.split("/")
                if len(parts) == 4 and len(parts[3]) >= 16:
                    asset_hashes.add(parts[3])
        if asset_hashes:
            orig_rows = list(
                await session.scalars(
                    select(AssetModel).where(
                        AssetModel.content_hash.in_(asset_hashes),
                        AssetModel.kind == "original",
                    )
                )
            )
            if orig_rows:
                orig_ids = [r.id for r in orig_rows]
                hash_by_orig_id = {r.id: r.content_hash for r in orig_rows}
                prev_rows = list(
                    await session.scalars(
                        select(AssetModel).where(
                            AssetModel.derived_from.in_(orig_ids),
                            AssetModel.kind == "preview",
                        )
                    )
                )
                for pr in prev_rows:
                    if not pr.derived_from or len(pr.content_hash) < 4:
                        continue
                    orig_h = hash_by_orig_id.get(pr.derived_from)
                    if not orig_h:
                        continue
                    pfname = (pr.filename or "").lower()
                    pext = f".{pfname.rsplit('.', 1)[-1]}" if "." in pfname else ""
                    pkey = f"assets/{pr.content_hash[:2]}/{pr.content_hash[2:4]}/{pr.content_hash}"
                    preview_by_orig_hash[orig_h] = (pkey, pext)

    resolved: list[str] = []
    seen_keys: set[str] = set()
    for raw in raw_urls:
        item = (raw or "").strip()
        if not item:
            continue
        key, frag = _extract_storage_key_from_legacy_url(item)
        if key is not None:
            if storage is None:
                continue
            ext = _extract_ext_from_key_or_frag(key, frag)
            # Upgrade original asset videos (and non-web RAW/HEIC images) to their browser-playable preview
            if key.startswith("assets/"):
                parts = key.split("/")
                if len(parts) == 4 and parts[3] in preview_by_orig_hash:
                    pkey, pext = preview_by_orig_hash[parts[3]]
                    if ext in _VIDEO_EXTS or pext in _VIDEO_EXTS or ext in _NON_WEB_IMAGE_EXTS:
                        if await storage.exists(key=pkey) is not None:
                            key = pkey
                            ext = pext or ext
            try:
                if await storage.exists(key=key) is None:
                    continue
                key, ext = await _ensure_web_playable_video_key(key, ext, storage)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                ct = _inline_content_type_for_ext(ext)
                url = await storage.presign_download(
                    key=key,
                    expires_in=14400,
                    content_type=ct,
                )
                if url:
                    resolved.append(f"{url}#ext={ext}" if ext else url)
            except Exception:
                continue
        else:
            resolved.append(item)
    return resolved


async def _resolve_project_preview_urls(
    project_ids: set[str],
    session: AsyncSession,
    storage: MediaStorage | None,
    per_project_limit: int = 4,
) -> dict[str, list[str]]:
    """Dynamically presign up to N existing project photo & video URLs, preferring web previews."""
    if not project_ids or storage is None:
        return {}
    rows = list(
        await session.scalars(
            select(AssetModel)
            .where(
                AssetModel.project_id.in_(project_ids),
                AssetModel.kind.in_(["preview", "original"]),
            )
            .order_by(AssetModel.created_at.asc())
        )
    )
    # Group by original asset id so we deduplicate and prefer `preview` for videos / RAW / HEIC
    grouped: dict[str, dict[str, dict[str, AssetModel]]] = {}
    order_by_proj: dict[str, list[str]] = {}
    for row in rows:
        fname = (row.filename or "").lower()
        if fname.endswith((".pdf", ".zip", ".rar", ".doc", ".docx", ".txt")):
            continue
        root_id = str(row.derived_from or row.id)
        proj_groups = grouped.setdefault(row.project_id, {})
        if root_id not in proj_groups:
            proj_groups[root_id] = {}
            order_by_proj.setdefault(row.project_id, []).append(root_id)
        proj_groups[root_id][row.kind] = row

    resolved: dict[str, list[str]] = {}
    for proj_id, root_ids in order_by_proj.items():
        urls: list[str] = []
        seen_hashes: set[str] = set()
        for root_id in root_ids:
            if len(urls) >= per_project_limit:
                break
            pair = grouped[proj_id][root_id]
            orig = pair.get("original")
            prev = pair.get("preview")
            orig_fname = (orig.filename if orig else prev.filename if prev else "").lower()
            orig_ext = f".{orig_fname.rsplit('.', 1)[-1]}" if "." in orig_fname else ""
            # Prefer transcoded preview for videos and non-web photo formats; otherwise preview or original
            candidates: list[AssetModel] = []
            if prev is not None and (orig_ext in _VIDEO_EXTS or orig_ext in _NON_WEB_IMAGE_EXTS):
                candidates = [c for c in (prev, orig) if c is not None]
            else:
                candidates = [c for c in (orig, prev) if c is not None]

            for cand in candidates:
                h = cand.content_hash
                if len(h) < 4 or h in seen_hashes:
                    continue
                key = f"assets/{h[:2]}/{h[2:4]}/{h}"
                cfname = (cand.filename or "").lower()
                ext = f".{cfname.rsplit('.', 1)[-1]}" if "." in cfname else orig_ext
                try:
                    if await storage.exists(key=key) is None:
                        continue
                    key, ext = await _ensure_web_playable_video_key(key, ext, storage)
                    ct = _inline_content_type_for_ext(ext)
                    url = await storage.presign_download(
                        key=key,
                        expires_in=14400,
                        content_type=ct,
                    )
                    if url:
                        seen_hashes.add(h)
                        urls.append(f"{url}#ext={ext}" if ext else url)
                        break
                except Exception:
                    continue
        if urls:
            resolved[proj_id] = urls
    return resolved


async def _load_community_feed(
    session: AsyncSession,
    storage: MediaStorage | None = None,
    viewer_id: str | None = None,
) -> CommunityFeedResponse:
    post_rows = list(
        await session.scalars(
            select(CommunityPostModel).order_by(CommunityPostModel.created_at.desc())
        )
    )
    # Hide archived posts from other users; keep owner's own archived posts visible
    # with `is_archived=True` so the creator can manage and unarchive them.
    post_rows = [
        p
        for p in post_rows
        if not p.is_archived or (viewer_id is not None and p.creator_id == viewer_id)
    ]
    comment_rows = list(
        await session.scalars(
            select(CommunityCommentModel).order_by(CommunityCommentModel.created_at.asc())
        )
    )
    follower_rows = list(
        await session.scalars(
            select(CommunityFollowerModel).order_by(CommunityFollowerModel.created_at.desc())
        )
    )
    collab_rows = list(
        await session.scalars(
            select(CommunityCollaborationModel).order_by(
                CommunityCollaborationModel.created_at.desc()
            )
        )
    )
    auto_follow_rows = list(await session.scalars(select(CommunityAutoFollowModel)))

    # Refresh live user avatars AND active subscription plan badge for every creator & commenter.
    creator_ids = {p.creator_id for p in post_rows if p.creator_id}
    comment_author_ids = {cm.author_id for cm in comment_rows if cm.author_id}
    all_user_ids = creator_ids | comment_author_ids
    live_avatars: dict[str, str] = {}
    live_plans: dict[str, tuple[str, str]] = {}
    known_user_ids: set[str] = set()
    user_id_by_name: dict[str, str] = {}
    all_users_for_lookup = list(await session.scalars(select(UserModel)))
    for u in all_users_for_lookup:
        full_lower = f"{u.first_name} {u.last_name}".strip().lower()
        if full_lower:
            user_id_by_name[full_lower] = u.id
        if u.email:
            user_id_by_name[u.email.lower()] = u.id
    if all_user_ids:
        user_rows = [u for u in all_users_for_lookup if u.id in all_user_ids]
        for u in user_rows:
            known_user_ids.add(u.id)
            if u.avatar_key and storage is not None:
                url = await _resolve_avatar(u.avatar_key, storage)
                if url:
                    live_avatars[u.id] = url
        for cid in creator_ids:
            try:
                ent = await resolve_entitlements(session, cid)
                live_plans[cid] = (ent.plan.code, ent.plan.name)
            except Exception:
                continue

    comments_by_post: dict[str, list[CommunityCommentDto]] = {}
    for cm in comment_rows:
        resolved_author_id = cm.author_id or user_id_by_name.get((cm.author_name or "").strip().lower())
        resolved_avatar = (
            live_avatars.get(resolved_author_id, "")
            if resolved_author_id and resolved_author_id in known_user_ids
            else cm.author_avatar
        )
        comments_by_post.setdefault(cm.post_id, []).append(
            CommunityCommentDto(
                id=cm.id,
                author_id=resolved_author_id,
                author_name=cm.author_name,
                author_role="client" if cm.author_role == "client" else "creator",
                author_avatar=resolved_avatar,
                text=cm.text,
                created_at=_format_relative_time(cm.created_at, cm.created_at_label),
                created_at_iso=_to_iso(cm.created_at),
            )
        )

    posts_needing_media = {
        p.project_id
        for p in post_rows
        if p.project_id and (not p.media_urls_json or p.media_urls_json.strip() in ("[]", ""))
    }
    project_media_map = await _resolve_project_preview_urls(
        posts_needing_media, session, storage, per_project_limit=4
    )

    posts = []
    for p in post_rows:
        try:
            raw_media_urls = json.loads(p.media_urls_json) if p.media_urls_json else []
        except json.JSONDecodeError:
            raw_media_urls = []
        media_urls = await _resolve_stored_media_urls(raw_media_urls, storage, session=session)
        if not media_urls and p.project_id in project_media_map:
            media_urls = project_media_map[p.project_id]
        posts.append(
            CommunityPostDto(
                id=p.id,
                project_id=p.project_id,
                project_title=p.project_title,
                project_type=p.project_type,
                client_name=p.client_name,
                location=p.location,
                venue_distance_km=p.venue_distance_km,
                completed_date=p.completed_date,
                deliverables_summary=p.deliverables_summary,
                creator_id=p.creator_id,
                creator_name=p.creator_name,
                creator_handle=p.creator_handle,
                creator_specialization=p.creator_specialization,
                creator_avatar=(
                    live_avatars.get(p.creator_id, "")
                    if p.creator_id in known_user_ids
                    else p.creator_avatar
                ),
                creator_subscription_plan_code=live_plans.get(p.creator_id, ("", ""))[0],
                creator_subscription_plan_name=live_plans.get(p.creator_id, ("", ""))[1],
                caption=p.caption,
                media_urls=media_urls,
                likes_count=p.likes_count,
                liked_by_me=p.liked_by_me,
                is_archived=bool(p.is_archived),
                comments=comments_by_post.get(p.id, []),
                created_at=_format_relative_time(p.created_at, p.created_at_label),
                created_at_iso=_to_iso(p.created_at),
            )
        )

    followers = [
        CommunityFollowerDto(
            id=f.id,
            name=f.name,
            handle=f.handle,
            role="client" if f.role == "client" else "creator",
            specialization=f.specialization,
            avatar=f.avatar,
            followed_at=_format_relative_time(f.created_at, f.followed_at),
            followed_at_iso=_to_iso(f.created_at),
            auto_followed_via_like=f.auto_followed_via_like,
        )
        for f in follower_rows
    ]

    collaborations = [
        CommunityCollaborationRequestDto(
            id=c.id,
            post_id=c.post_id,
            project_title=c.project_title,
            requester_name=c.requester_name,
            requester_role="client" if c.requester_role == "client" else "creator",
            requester_avatar=c.requester_avatar,
            target_creator_id=c.target_creator_id,
            target_creator_name=c.target_creator_name,
            proposed_role=c.proposed_role,
            proposed_date=c.proposed_date,
            budget_or_split=c.budget_or_split,
            message=c.message,
            status=(
                "accepted"
                if c.status == "accepted"
                else "declined"
                if c.status == "declined"
                else "pending"
            ),
            direction="outgoing" if c.direction == "outgoing" else "incoming",
            created_at=_format_relative_time(c.created_at, c.created_at_label),
        )
        for c in collab_rows
    ]

    return CommunityFeedResponse(
        posts=posts,
        followers=followers,
        followers_count=len(followers),
        collaborations=collaborations,
        auto_followed_creator_ids=list({af.target_creator_id for af in auto_follow_rows}),
    )


@router.get("/community/feed", response_model=CommunityFeedResponse)
async def get_community_feed(
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
    caller: OptionalUserDep = None,
) -> CommunityFeedResponse:
    return await _load_community_feed(
        session, storage, viewer_id=str(caller.id) if caller is not None else None
    )


@router.get("/community/followers", response_model=CommunityFollowersResponse)
async def get_community_followers(
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
    creator_id: str | None = None,
    caller: OptionalUserDep = None,
) -> CommunityFollowersResponse:
    """Public/profile followers list ONLY — scoped to the requested or signed-in creator."""
    target_creator_id = creator_id or (
        str(caller.id) if caller is not None and caller.role is UserRole.CREATOR else None
    )
    if target_creator_id:
        follower_rows = list(
            await session.scalars(
                select(CommunityFollowerModel)
                .where(CommunityFollowerModel.creator_id == target_creator_id)
                .order_by(CommunityFollowerModel.created_at.desc())
            )
        )
        followers = [
            CommunityFollowerDto(
                id=f.id,
                name=f.name,
                handle=f.handle,
                role="client" if f.role == "client" else "creator",
                specialization=f.specialization,
                avatar=f.avatar,
                followed_at=_format_relative_time(f.created_at, f.followed_at),
                followed_at_iso=_to_iso(f.created_at),
                auto_followed_via_like=f.auto_followed_via_like,
            )
            for f in follower_rows
        ]
        return CommunityFollowersResponse(
            followers=followers,
            followers_count=len(followers),
        )
    feed = await _load_community_feed(session, storage)
    return CommunityFollowersResponse(
        followers=feed.followers,
        followers_count=feed.followers_count,
    )


async def _load_community_creator_profile(
    creator_id: str,
    actor: CurrentActiveUserDep,
    session: AsyncSession,
    storage: MediaStorage | None = None,
) -> CommunityCreatorProfileResponse:
    user_row = await session.get(UserModel, creator_id)
    studio_row = await session.get(CreatorStudioModel, creator_id)
    post_rows = list(
        await session.scalars(
            select(CommunityPostModel)
            .where(CommunityPostModel.creator_id == creator_id)
            .order_by(CommunityPostModel.created_at.desc())
        )
    )
    if str(actor.id) != creator_id:
        post_rows = [p for p in post_rows if not p.is_archived]

    if user_row is None and studio_row is None and not post_rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Creator profile not found.",
        )

    post_ids = [p.id for p in post_rows]
    comment_rows: list[CommunityCommentModel] = []
    if post_ids:
        comment_rows = list(
            await session.scalars(
                select(CommunityCommentModel)
                .where(CommunityCommentModel.post_id.in_(post_ids))
                .order_by(CommunityCommentModel.created_at.asc())
            )
        )
    all_users_for_lookup = list(await session.scalars(select(UserModel)))
    user_id_by_name: dict[str, str] = {}
    for u in all_users_for_lookup:
        full_lower = f"{u.first_name} {u.last_name}".strip().lower()
        if full_lower:
            user_id_by_name[full_lower] = u.id
        if u.email:
            user_id_by_name[u.email.lower()] = u.id
    comments_by_post: dict[str, list[CommunityCommentDto]] = {}
    for cm in comment_rows:
        resolved_author_id = cm.author_id or user_id_by_name.get((cm.author_name or "").strip().lower())
        comments_by_post.setdefault(cm.post_id, []).append(
            CommunityCommentDto(
                id=cm.id,
                author_id=resolved_author_id,
                author_name=cm.author_name,
                author_role="client" if cm.author_role == "client" else "creator",
                author_avatar=cm.author_avatar,
                text=cm.text,
                created_at=_format_relative_time(cm.created_at, cm.created_at_label),
                created_at_iso=_to_iso(cm.created_at),
            )
        )

    live_avatar = ""
    if user_row is not None and user_row.avatar_key:
        live_avatar = await _resolve_avatar(user_row.avatar_key, storage)
    elif user_row is None and post_rows:
        live_avatar = post_rows[0].creator_avatar or ""

    posts_needing_media = {
        p.project_id
        for p in post_rows
        if p.project_id and (not p.media_urls_json or p.media_urls_json.strip() in ("[]", ""))
    }
    project_media_map = await _resolve_project_preview_urls(
        posts_needing_media, session, storage, per_project_limit=6
    )

    posts: list[CommunityPostDto] = []
    for p in post_rows:
        try:
            raw_media_urls = json.loads(p.media_urls_json) if p.media_urls_json else []
        except json.JSONDecodeError:
            raw_media_urls = []
        media_urls = await _resolve_stored_media_urls(raw_media_urls, storage, session=session)
        if not media_urls and p.project_id in project_media_map:
            media_urls = project_media_map[p.project_id]
        posts.append(
            CommunityPostDto(
                id=p.id,
                project_id=p.project_id,
                project_title=p.project_title,
                project_type=p.project_type,
                client_name=p.client_name,
                location=p.location,
                venue_distance_km=p.venue_distance_km,
                completed_date=p.completed_date,
                deliverables_summary=p.deliverables_summary,
                creator_id=p.creator_id,
                creator_name=p.creator_name,
                creator_handle=p.creator_handle,
                creator_specialization=p.creator_specialization,
                creator_avatar=live_avatar,
                caption=p.caption,
                media_urls=media_urls,
                likes_count=p.likes_count,
                liked_by_me=p.liked_by_me,
                is_archived=bool(p.is_archived),
                comments=comments_by_post.get(p.id, []),
                created_at=_format_relative_time(p.created_at, p.created_at_label),
                created_at_iso=_to_iso(p.created_at),
            )
        )

    portfolio_rows = list(
        await session.scalars(
            select(PortfolioItemModel)
            .where(PortfolioItemModel.creator_id == creator_id)
            .order_by(
                PortfolioItemModel.featured.desc(),
                PortfolioItemModel.sort_order.asc(),
                PortfolioItemModel.created_at.desc(),
            )
        )
    )
    portfolio_items = [
        CommunityCreatorPortfolioItemDto(
            id=item.id,
            title=item.title,
            subtitle=item.subtitle or "",
            category=item.category or "",
            media_type=item.media_type or "photo",
            media_url=item.media_url or "",
            description=item.description or "",
            client_name=item.client_name or "",
            location=item.location or "",
            shoot_year=item.shoot_year or "",
            featured=bool(item.featured),
            gallery_images=list(item.gallery_images or []),
        )
        for item in portfolio_rows
    ]

    follower_rows = list(
        await session.scalars(
            select(CommunityFollowerModel)
            .where(CommunityFollowerModel.creator_id == creator_id)
            .order_by(CommunityFollowerModel.created_at.desc())
        )
    )
    followers = [
        CommunityFollowerDto(
            id=f.id,
            name=f.name,
            handle=f.handle,
            role="client" if f.role == "client" else "creator",
            specialization=f.specialization,
            avatar=f.avatar,
            followed_at=_format_relative_time(f.created_at, f.followed_at),
            followed_at_iso=_to_iso(f.created_at),
            auto_followed_via_like=f.auto_followed_via_like,
        )
        for f in follower_rows
    ]

    auto_follow_rows = list(
        await session.scalars(
            select(CommunityAutoFollowModel).where(
                CommunityAutoFollowModel.target_creator_id == creator_id
            )
        )
    )
    followed_by_me = any(af.follower_user_id == str(actor.id) for af in auto_follow_rows)
    followers_count = max(len(followers), len({af.follower_user_id for af in auto_follow_rows}))

    completed_projects_count = await session.scalar(
        select(func.count(ProjectModel.id)).where(
            ProjectModel.creator_id == creator_id,
            ProjectModel.stage.in_(["delivered", "closed"]),
        )
    )
    completed_jobs_count = max(int(completed_projects_count or 0), len(posts))

    # Build deduplicated live photo gallery from studio cover, posts, and portfolio items.
    photos: list[str] = []
    seen_photos: set[str] = set()

    def _add_photo(url: str | None) -> None:
        cleaned = (url or "").strip()
        if cleaned and cleaned not in seen_photos:
            seen_photos.add(cleaned)
            photos.append(cleaned)

    for p in posts:
        for url in p.media_urls:
            _add_photo(url)
    for item in portfolio_items:
        _add_photo(item.media_url)
        for img in item.gallery_images:
            _add_photo(img)

    cover_url = ""
    if studio_row is not None and studio_row.cover_url:
        cover_url = studio_row.cover_url
    elif portfolio_items and portfolio_items[0].media_url:
        cover_url = portfolio_items[0].media_url
    elif photos:
        cover_url = photos[0]

    display_name = ""
    if user_row is not None:
        display_name = f"{user_row.first_name or ''} {user_row.last_name or ''}".strip() or user_row.email
    if not display_name and studio_row is not None and studio_row.studio_name:
        display_name = studio_row.studio_name
    if not display_name and post_rows:
        display_name = post_rows[0].creator_name

    studio_name = (studio_row.studio_name if studio_row else "") or display_name
    handle = (
        post_rows[0].creator_handle
        if post_rows and post_rows[0].creator_handle
        else f"@{(studio_row.slug if studio_row and studio_row.slug else display_name.lower().replace(' ', ''))}"
    )

    city = (studio_row.city if studio_row else "") or ""
    country = (studio_row.country if studio_row else "") or ""
    location = ", ".join(part for part in (city, country) if part)
    if not location and post_rows:
        location = post_rows[0].location or ""

    specialization = (
        (studio_row.specialization if studio_row else "")
        or (post_rows[0].creator_specialization if post_rows else "")
        or "Cabmora Creator"
    )

    joined_at = ""
    if user_row is not None and user_row.created_at:
        joined_at = f"Joined {user_row.created_at.strftime('%B %Y')}"

    sub_plan_code = ""
    sub_plan_name = ""
    sub_status = ""
    try:
        ent = await resolve_entitlements(session, creator_id)
        sub_plan_code = ent.plan.code
        sub_plan_name = ent.plan.name
        sub_status = ent.subscription.status
    except Exception:
        pass

    return CommunityCreatorProfileResponse(
        creator_id=creator_id,
        name=display_name,
        studio_name=studio_name,
        slug=(studio_row.slug if studio_row else "") or "",
        handle=handle,
        avatar_url=live_avatar,
        cover_url=cover_url,
        specialization=specialization,
        categories=list(studio_row.categories or []) if studio_row else [],
        bio=(studio_row.bio if studio_row else "") or "",
        city=city,
        country=country,
        location=location,
        experience_years=int(studio_row.experience_years or 0) if studio_row else 0,
        team_size=(studio_row.team_size if studio_row else "") or "",
        currency=(studio_row.currency if studio_row else "") or "GBP (£)",
        day_rate=int(studio_row.day_rate or 0) if studio_row else 0,
        socials=dict(studio_row.socials or {}) if studio_row else {},
        is_published=bool(studio_row.is_published) if studio_row else False,
        is_verified=True,
        joined_at=joined_at,
        subscription_plan_code=sub_plan_code,
        subscription_plan_name=sub_plan_name,
        subscription_status=sub_status,
        followers_count=followers_count,
        completed_jobs_count=completed_jobs_count,
        posts_count=len(posts),
        total_likes=sum(p.likes_count for p in posts),
        followed_by_me=followed_by_me,
        is_own_profile=(str(actor.id) == creator_id),
        posts=posts,
        portfolio_items=portfolio_items,
        photos=photos,
        followers=followers,
    )


@router.post(
    "/community/media/upload",
    response_model=CommunityMediaUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_community_media(
    actor: CurrentActiveUserDep,
    file: UploadFile = File(...),
    storage: OptionalStorageDep = None,
) -> CommunityMediaUploadResponse:
    """Upload a photo or video directly for a Cabmora Community post (persisted in R2/local storage)."""
    if storage is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Media storage is not configured.",
        )
    content_type = (file.content_type or "").lower()
    fname = file.filename or "upload"
    ext = f".{fname.rsplit('.', 1)[-1].lower()}" if "." in fname else ""
    is_vid = content_type.startswith("video/") or ext in {
        ".mp4",
        ".mov",
        ".webm",
        ".m4v",
        ".ogg",
        ".ogv",
        ".mkv",
        ".avi",
        ".3gp",
    }
    is_img = content_type.startswith("image/") or ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}
    if not (is_vid or is_img):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please upload an image (JPG, PNG, WEBP) or video (MP4, MOV, WEBM).",
        )
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Community media uploads are limited to 100 MB per file.",
        )
    safe_ext = ext if ext else (".mp4" if is_vid else ".jpg")
    resolved_ct = content_type or ("video/mp4" if is_vid else "image/jpeg")
    if is_vid:
        web_mp4 = await transcode_bytes_to_web_mp4(data, source_filename=fname)
        if web_mp4:
            data = web_mp4
            safe_ext = ".mp4"
            resolved_ct = "video/mp4"
        elif resolved_ct == "video/quicktime":
            resolved_ct = "video/mp4"
    key = f"community/{actor.id}/{uuid4().hex}{safe_ext}"
    await storage.write(key=key, data=data, content_type=resolved_ct)
    preview_url = await storage.presign_download(
        key=key,
        expires_in=14400,
        content_type=resolved_ct,
    )
    frag = f"#ext={safe_ext}"
    return CommunityMediaUploadResponse(
        storage_ref=f"storage://{key}{frag}",
        preview_url=f"{preview_url}{frag}",
        media_type="video" if is_vid else "image",
        filename=fname,
    )


@router.get(
    "/community/creators/{creator_id}",
    response_model=CommunityCreatorProfileResponse,
)
async def get_community_creator_profile(
    creator_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityCreatorProfileResponse:
    """Return full live Facebook-style profile for a creator who posted in Community."""
    return await _load_community_creator_profile(creator_id, actor, session, storage)


@router.post(
    "/community/creators/{creator_id}/follow",
    response_model=CommunityCreatorProfileResponse,
)
async def toggle_follow_community_creator(
    creator_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityCreatorProfileResponse:
    """Toggle follow/unfollow for a creator in Community and return their updated profile."""
    if str(actor.id) != creator_id:
        existing_edge = await session.scalar(
            select(CommunityAutoFollowModel).where(
                CommunityAutoFollowModel.follower_user_id == str(actor.id),
                CommunityAutoFollowModel.target_creator_id == creator_id,
            )
        )
        actor_name = actor.full_name or actor.email
        actor_handle = f"@{(actor.first_name or 'member').lower()}"
        if existing_edge is not None:
            await session.delete(existing_edge)
            await session.execute(
                delete(CommunityFollowerModel).where(
                    CommunityFollowerModel.creator_id == creator_id,
                    CommunityFollowerModel.name == actor_name,
                )
            )
        else:
            now = datetime.now(timezone.utc)
            session.add(
                CommunityAutoFollowModel(
                    id=f"af-{uuid4().hex[:10]}",
                    follower_user_id=str(actor.id),
                    target_creator_id=creator_id,
                    created_at=now,
                )
            )
            avatar_url = await _resolve_avatar(actor.avatar_key, storage)
            session.add(
                CommunityFollowerModel(
                    id=f"fol-{uuid4().hex[:10]}",
                    creator_id=creator_id,
                    name=actor_name,
                    handle=actor_handle,
                    role="client" if actor.role is UserRole.CUSTOMER else "creator",
                    specialization=(
                        "Cabmora Client"
                        if actor.role is UserRole.CUSTOMER
                        else "Cabmora Creator"
                    ),
                    avatar=avatar_url,
                    followed_at="Just now",
                    auto_followed_via_like=False,
                    created_at=now,
                )
            )
        await session.commit()
    return await _load_community_creator_profile(creator_id, actor, session, storage)


@router.post(
    "/community/posts/share-completed-job",
    response_model=CommunityFeedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def share_completed_job_to_community(
    body: CommunityShareCompletedJobRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    creator_name = actor.full_name or actor.email
    handle = f"@{(actor.first_name or 'creator').lower()}"
    avatar_url = await _resolve_avatar(actor.avatar_key, storage)

    resolved_media_refs: list[str] = list(body.media_urls or [])
    if body.project_id:
        await _assert_project_access(session, actor, body.project_id, require_manage=True)
    if body.asset_ids:
        asset_stmt = select(AssetModel).where(AssetModel.id.in_(body.asset_ids))
        if body.project_id:
            asset_stmt = asset_stmt.where(AssetModel.project_id == body.project_id)
        selected_assets = list(await session.scalars(asset_stmt))
        assets_by_id = {a.id: a for a in selected_assets}
        preview_rows = list(
            await session.scalars(
                select(AssetModel).where(
                    AssetModel.derived_from.in_(body.asset_ids),
                    AssetModel.kind == "preview",
                )
            )
        )
        preview_by_original = {p.derived_from: p for p in preview_rows if p.derived_from}
        for aid in body.asset_ids:
            asset = assets_by_id.get(aid)
            if asset is None or len(asset.content_hash) < 4:
                continue
            target = (
                preview_by_original.get(asset.id, asset)
                if is_video_filename(asset.filename)
                else asset
            )
            fname = (target.filename or asset.filename or "").lower()
            ext = f".{fname.rsplit('.', 1)[-1]}" if "." in fname else ""
            key = f"assets/{target.content_hash[:2]}/{target.content_hash[2:4]}/{target.content_hash}"
            ref = f"storage://{key}#ext={ext}" if ext else f"storage://{key}"
            if ref not in resolved_media_refs:
                resolved_media_refs.append(ref)

    new_post = CommunityPostModel(
        id=f"post-{uuid4().hex[:10]}",
        project_id=body.project_id,
        project_title=body.project_title,
        project_type=body.project_type,
        client_name=body.client_name,
        location=body.location,
        venue_distance_km=0.0,
        completed_date="Completed & Delivered",
        deliverables_summary=body.deliverables_summary,
        creator_id=str(actor.id),
        creator_name=creator_name,
        creator_handle=handle,
        creator_specialization="Cabmora Creator",
        creator_avatar=avatar_url,
        caption=body.caption,
        media_urls_json=json.dumps(resolved_media_refs),
        likes_count=0,
        liked_by_me=False,
        created_at_label="Just now",
        created_at=datetime.now(timezone.utc),
    )
    session.add(new_post)
    await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.patch("/community/posts/{post_id}", response_model=CommunityFeedResponse)
async def update_community_post(
    post_id: str,
    body: CommunityPostUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    """Update/edit a community post (owner or admin only)."""
    post = await session.get(CommunityPostModel, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    if actor.role is not UserRole.ADMIN and post.creator_id != str(actor.id):
        raise HTTPException(status_code=403, detail="You can only edit your own posts.")
    if body.caption is not None:
        post.caption = body.caption.strip()
    if body.project_title is not None:
        post.project_title = body.project_title.strip()
    if body.project_type is not None:
        post.project_type = body.project_type.strip()
    if body.location is not None:
        post.location = body.location.strip()
    if body.deliverables_summary is not None:
        post.deliverables_summary = body.deliverables_summary.strip()
    await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.post("/community/posts/{post_id}/archive", response_model=CommunityFeedResponse)
async def archive_community_post(
    post_id: str,
    body: CommunityPostArchiveRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    """Archive or unarchive a community post (owner or admin only)."""
    post = await session.get(CommunityPostModel, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    if actor.role is not UserRole.ADMIN and post.creator_id != str(actor.id):
        raise HTTPException(status_code=403, detail="You can only archive your own posts.")
    post.is_archived = bool(body.archived)
    await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.delete("/community/posts/{post_id}", response_model=CommunityFeedResponse)
async def delete_community_post(
    post_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    """Permanently delete a community post and its comments (owner or admin only)."""
    post = await session.get(CommunityPostModel, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found.")
    if actor.role is not UserRole.ADMIN and post.creator_id != str(actor.id):
        raise HTTPException(status_code=403, detail="You can only delete your own posts.")
    await session.execute(
        delete(CommunityCommentModel).where(CommunityCommentModel.post_id == post_id)
    )
    await session.delete(post)
    await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.post("/community/posts/{post_id}/like", response_model=CommunityFeedResponse)
async def toggle_like_community_post(
    post_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    """First like on a creator's post automatically follows that creator in Postgres."""
    post = await session.get(CommunityPostModel, post_id)
    if post is not None:
        if not post.liked_by_me:
            post.liked_by_me = True
            post.likes_count += 1
            existing_edge = await session.scalar(
                select(CommunityAutoFollowModel).where(
                    CommunityAutoFollowModel.follower_user_id == str(actor.id),
                    CommunityAutoFollowModel.target_creator_id == post.creator_id,
                )
            )
            if existing_edge is None:
                now = datetime.now(timezone.utc)
                session.add(
                    CommunityAutoFollowModel(
                        id=f"af-{uuid4().hex[:10]}",
                        follower_user_id=str(actor.id),
                        target_creator_id=post.creator_id,
                        created_at=now,
                    )
                )
                if str(actor.id) != post.creator_id:
                    avatar_url = await _resolve_avatar(actor.avatar_key, storage)
                    session.add(
                        CommunityFollowerModel(
                            id=f"fol-{uuid4().hex[:10]}",
                            creator_id=post.creator_id,
                            name=actor.full_name or actor.email,
                            handle=f"@{(actor.first_name or 'member').lower()}",
                            role="client" if actor.role is UserRole.CUSTOMER else "creator",
                            specialization="Cabmora Client" if actor.role is UserRole.CUSTOMER else "Cabmora Creator",
                            avatar=avatar_url,
                            followed_at="Just now",
                            auto_followed_via_like=True,
                            created_at=now,
                        )
                    )
        else:
            post.liked_by_me = False
            post.likes_count = max(0, post.likes_count - 1)
        await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.post("/community/posts/{post_id}/comments", response_model=CommunityFeedResponse)
async def comment_on_community_post(
    post_id: str,
    body: CommunityCommentRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    post = await session.get(CommunityPostModel, post_id)
    if post is not None:
        avatar_url = await _resolve_avatar(actor.avatar_key, storage)
        session.add(
            CommunityCommentModel(
                id=f"cm-{uuid4().hex[:10]}",
                post_id=post_id,
                author_id=str(actor.id),
                author_name=actor.full_name or actor.email,
                author_role=body.author_role,
                author_avatar=avatar_url,
                text=body.text,
                created_at_label="Just now",
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.post("/community/collaborations", response_model=CommunityFeedResponse)
async def request_community_collaboration(
    body: CommunityCollaborationCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    avatar_url = await _resolve_avatar(actor.avatar_key, storage)
    session.add(
        CommunityCollaborationModel(
            id=f"col-{uuid4().hex[:10]}",
            post_id=body.post_id,
            project_title=body.project_title,
            requester_name=actor.full_name or actor.email,
            requester_role=body.requester_role,
            requester_avatar=avatar_url,
            target_creator_id=body.target_creator_id,
            target_creator_name=body.target_creator_name,
            proposed_role=body.proposed_role,
            proposed_date=body.proposed_date,
            budget_or_split=body.budget_or_split,
            message=body.message,
            status="pending",
            direction="outgoing",
            created_at_label="Just now",
            created_at=datetime.now(timezone.utc),
        )
    )
    await session.commit()
    try:
        target_user = (
            await session.get(UserModel, body.target_creator_id)
            if body.target_creator_id
            else None
        )
        if target_user and target_user.email and str(target_user.id) != str(actor.id):
            base_url = get_settings().public_base_url.rstrip("/")
            await get_email_sender().send_collaboration_request(
                to=target_user.email,
                recipient_first_name=target_user.first_name or "there",
                requester_name=actor.full_name or actor.email,
                requester_role=body.requester_role,
                project_title=body.project_title,
                proposed_role=body.proposed_role,
                proposed_date=body.proposed_date,
                budget_or_split=body.budget_or_split,
                message=body.message,
                community_url=f"{base_url}/community",
                reply_to=actor.email,
            )
    except Exception:
        pass
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


@router.post(
    "/community/collaborations/{collab_id}/respond",
    response_model=CommunityFeedResponse,
)
async def respond_community_collaboration(
    collab_id: str,
    body: CommunityCollaborationRespondRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
) -> CommunityFeedResponse:
    col = await session.get(CommunityCollaborationModel, collab_id)
    if col is not None:
        col.status = "accepted" if body.action == "accept" else "declined"
        await session.commit()
        try:
            all_users = list(await session.scalars(select(UserModel)))
            req_name_lower = (col.requester_name or "").strip().lower()
            requester_user = next(
                (
                    u
                    for u in all_users
                    if f"{u.first_name} {u.last_name}".strip().lower() == req_name_lower
                    or (u.email or "").strip().lower() == req_name_lower
                ),
                None,
            )
            if requester_user and requester_user.email and str(requester_user.id) != str(actor.id):
                base_url = get_settings().public_base_url.rstrip("/")
                comm_path = (
                    "/client/community"
                    if requester_user.role == UserRole.CUSTOMER.value
                    else "/community"
                )
                await get_email_sender().send_collaboration_response(
                    to=requester_user.email,
                    recipient_first_name=requester_user.first_name or "there",
                    creator_name=actor.full_name or col.target_creator_name or "A creator",
                    project_title=col.project_title,
                    proposed_role=col.proposed_role,
                    status=col.status,
                    community_url=f"{base_url}{comm_path}",
                    reply_to=actor.email,
                )
        except Exception:
            pass
    return await _load_community_feed(session, storage, viewer_id=str(actor.id))


# ── Creator Studio Team Management Endpoints (Postgres) ─────────────────────


def _team_row_to_dto(row: StudioTeamMemberModel) -> StudioTeamMemberDto:
    role = row.role if row.role in ("coordinator", "admin", "creator", "customer") else "coordinator"
    st = row.status if row.status in ("active", "pending", "suspended") else "active"
    return StudioTeamMemberDto(
        id=row.id,
        first_name=row.first_name,
        last_name=row.last_name,
        full_name=row.full_name,
        email=row.email,
        role=role,  # type: ignore[arg-type]
        status=st,  # type: ignore[arg-type]
        joined=row.joined,
        avatar_url=row.avatar_url,
    )


@router.get("/creators/me/team", response_model=list[StudioTeamMemberDto])
async def list_creator_team_members(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[StudioTeamMemberDto]:
    stmt = select(StudioTeamMemberModel).order_by(StudioTeamMemberModel.created_at.desc())
    if actor.role is not UserRole.ADMIN:
        stmt = stmt.where(StudioTeamMemberModel.owner_id == str(actor.id))
    rows = list(await session.scalars(stmt))
    return [_team_row_to_dto(r) for r in rows]


@router.post(
    "/creators/me/team",
    response_model=StudioTeamMemberCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_creator_team_member(
    body: StudioTeamMemberCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StudioTeamMemberCreateResponse:
    # Only internal staff/collaborators count towards paid staff seat allowances (clients never count).
    if body.role != "customer":
        await require_staff_seat_capacity(session, str(actor.id), actor.role)
    now = datetime.now(timezone.utc)
    fn = body.first_name.strip()
    ln = body.last_name.strip()
    row = StudioTeamMemberModel(
        id=f"tm-{uuid4().hex[:10]}",
        owner_id=str(actor.id),
        first_name=fn,
        last_name=ln,
        full_name=f"{fn} {ln}",
        email=body.email.strip().lower(),
        role=body.role,
        status="active",
        joined=now.strftime("%-d %b %Y"),
        created_at=now,
    )
    session.add(row)
    await session.commit()
    base_url = get_settings().public_base_url.rstrip("/")
    invite_url = f"{base_url}/accept-invite?token={uuid4().hex}"
    try:
        await get_email_sender().send_invite(
            to=row.email,
            first_name=fn or "Team Member",
            invite_url=invite_url,
            reply_to=actor.email,
        )
    except Exception:
        pass
    return StudioTeamMemberCreateResponse(member=_team_row_to_dto(row), invite_url=invite_url)


@router.patch("/creators/me/team/{member_id}", response_model=StudioTeamMemberDto)
async def update_creator_team_member(
    member_id: str,
    body: StudioTeamMemberUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StudioTeamMemberDto:
    row = await session.get(StudioTeamMemberModel, member_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Team member not found")
    if actor.role is not UserRole.ADMIN and row.owner_id != str(actor.id):
        raise HTTPException(status_code=403, detail="You do not have access to this team member.")
    if body.role is not None:
        row.role = body.role
    if body.status is not None:
        row.status = body.status
    await session.commit()
    return _team_row_to_dto(row)


# ── Individual Project Settings Endpoints (Postgres) ─────────────────────────


def _project_settings_to_dto(row: ProjectSettingsModel) -> ProjectSettingsDto:
    try:
        member_ids = json.loads(row.assigned_team_member_ids_json or "[]")
        if not isinstance(member_ids, list):
            member_ids = []
    except json.JSONDecodeError:
        member_ids = []

    team_assignments: list[ProjectTeamAssignmentDto] = []
    try:
        raw_assignments = json.loads(row.team_stage_assignments_json or "[]")
        if isinstance(raw_assignments, list):
            for item in raw_assignments:
                if isinstance(item, dict) and item.get("member_id"):
                    stages = item.get("stages")
                    team_assignments.append(
                        ProjectTeamAssignmentDto(
                            member_id=str(item["member_id"]),
                            stages=[str(s) for s in stages] if isinstance(stages, list) else [],
                            role_note=str(item.get("role_note") or ""),
                        )
                    )
    except json.JSONDecodeError:
        team_assignments = []

    # Backfill legacy member_ids into team_assignments when none recorded yet
    existing_assigned_ids = {a.member_id for a in team_assignments}
    for mid in member_ids:
        s_mid = str(mid)
        if s_mid not in existing_assigned_ids:
            team_assignments.append(
                ProjectTeamAssignmentDto(member_id=s_mid, stages=["all"], role_note="")
            )
            existing_assigned_ids.add(s_mid)

    merged_member_ids = list(dict.fromkeys([str(m) for m in member_ids] + [a.member_id for a in team_assignments]))

    privacy = (
        row.privacy_level
        if row.privacy_level
        in ("Private", "Team Only", "Client & Team Only", "Password Protected", "Public")
        else "Client & Team Only"
    )
    quality = (
        row.download_quality
        if row.download_quality in ("Original High-Res", "Web-Optimized (2K)", "Both")
        else "Original High-Res"
    )
    return ProjectSettingsDto(
        project_id=row.project_id,
        privacy_level=privacy,  # type: ignore[arg-type]
        access_password=row.access_password,
        expiration_date=row.expiration_date,
        disable_screenshots=row.disable_screenshots,
        enable_watermarks=row.enable_watermarks,
        allow_downloads=row.allow_downloads,
        download_quality=quality,  # type: ignore[arg-type]
        pin_protected=row.pin_protected,
        pin_code=row.pin_code,
        allow_commenting=row.allow_commenting,
        allow_proofing_notes=row.allow_proofing_notes,
        require_client_auth=row.require_client_auth,
        allow_sharing=row.allow_sharing,
        allow_guest_reshare=row.allow_guest_reshare,
        show_social_share=row.show_social_share,
        assigned_team_member_ids=merged_member_ids,
        team_assignments=team_assignments,
    )


@router.get("/projects/settings/all", response_model=list[ProjectSettingsDto])
async def list_all_project_settings(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ProjectSettingsDto]:
    scoped_ids = await _scoped_project_ids_for_actor(session, actor)
    if scoped_ids is None:
        rows = list(await session.scalars(select(ProjectSettingsModel)))
    elif scoped_ids:
        rows = list(
            await session.scalars(
                select(ProjectSettingsModel).where(
                    ProjectSettingsModel.project_id.in_(scoped_ids)
                )
            )
        )
    else:
        rows = []
    return [_project_settings_to_dto(r) for r in rows]


@router.get("/projects/{project_id}/settings", response_model=ProjectSettingsDto)
async def get_project_settings(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectSettingsDto:
    row = await session.get(ProjectSettingsModel, project_id)
    if row is None:
        return ProjectSettingsDto(
            project_id=project_id,
            assigned_team_member_ids=[],
        )
    return _project_settings_to_dto(row)


@router.put("/projects/{project_id}/settings", response_model=ProjectSettingsDto)
async def upsert_project_settings(
    project_id: str,
    body: ProjectSettingsUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectSettingsDto:
    await _assert_project_access(session, actor, project_id, require_manage=True)
    now = datetime.now(timezone.utc)
    row = await session.get(ProjectSettingsModel, project_id)
    prev_disable_screenshots = bool(row.disable_screenshots) if row is not None else False
    if body.disable_screenshots and not prev_disable_screenshots and actor.role is not UserRole.CUSTOMER:
        await require_feature(session, str(actor.id), "screenshot_prevention", actor.role)
    if row is None:
        row = ProjectSettingsModel(
            project_id=project_id,
            updated_at=now,
        )
        session.add(row)

    row.privacy_level = body.privacy_level
    row.access_password = body.access_password
    row.expiration_date = body.expiration_date
    row.disable_screenshots = body.disable_screenshots
    row.enable_watermarks = body.enable_watermarks
    row.allow_downloads = body.allow_downloads
    row.download_quality = body.download_quality
    row.pin_protected = body.pin_protected
    row.pin_code = body.pin_code
    row.allow_commenting = body.allow_commenting
    row.allow_proofing_notes = body.allow_proofing_notes
    row.require_client_auth = body.require_client_auth
    row.allow_sharing = body.allow_sharing
    row.allow_guest_reshare = body.allow_guest_reshare
    row.show_social_share = body.show_social_share
    row.assigned_team_member_ids_json = json.dumps(body.assigned_team_member_ids)
    if body.team_assignments is not None:
        normalized = [a.model_dump() for a in body.team_assignments]
        row.team_stage_assignments_json = json.dumps(normalized)
        row.assigned_team_member_ids_json = json.dumps(
            list(dict.fromkeys([a["member_id"] for a in normalized]))
        )
    row.updated_at = now

    await session.commit()
    return _project_settings_to_dto(row)


@router.put("/projects/{project_id}/team-assignments", response_model=ProjectSettingsDto)
async def update_project_team_assignments(
    project_id: str,
    body: ProjectTeamAssignmentsUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ProjectSettingsDto:
    """Assign team members to a project and/or specific project statuses/stages."""
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(status_code=403, detail="Only studio creators or admins can assign team members.")
    await _assert_project_access(session, actor, project_id, require_manage=True)
    has_stage_level_permissions = any(
        bool(a.stages) and "all" not in a.stages for a in body.team_assignments
    )
    if has_stage_level_permissions:
        await require_feature(session, str(actor.id), "advanced_staff_permissions", actor.role)
    now = datetime.now(timezone.utc)
    row = await session.get(ProjectSettingsModel, project_id)
    prev_disable_screenshots = bool(row.disable_screenshots) if row is not None else False
    if body.disable_screenshots and not prev_disable_screenshots and actor.role is not UserRole.CUSTOMER:
        await require_feature(session, str(actor.id), "screenshot_prevention", actor.role)
    if row is None:
        row = ProjectSettingsModel(
            project_id=project_id,
            updated_at=now,
        )
        session.add(row)

    normalized = [a.model_dump() for a in body.team_assignments]
    row.team_stage_assignments_json = json.dumps(normalized)
    row.assigned_team_member_ids_json = json.dumps(
        list(dict.fromkeys([a["member_id"] for a in normalized]))
    )
    row.updated_at = now
    await session.commit()
    return _project_settings_to_dto(row)


# ── Gallery Design & Send-to-Client Delivery Endpoints (Postgres) ────────────


def _parse_gallery_design(
    project_id: str,
    raw_json: str | None,
    proj: ProjectModel | None = None,
) -> GalleryDesignDto:
    data: dict = {}
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            data = {}
    default_title = proj.title if proj else ""
    default_date = (
        proj.event_date.strftime("%B %-d, %Y") if proj and proj.event_date else ""
    )
    merged = {
        "project_id": project_id,
        "gallery_title": data.get("gallery_title") or default_title,
        "event_date_label": data.get("event_date_label") or default_date,
        **{k: v for k, v in data.items() if k not in ("project_id", "gallery_title", "event_date_label")},
    }
    if data.get("gallery_title"):
        merged["gallery_title"] = data["gallery_title"]
    if data.get("event_date_label"):
        merged["event_date_label"] = data["event_date_label"]
    try:
        return GalleryDesignDto(**merged)
    except Exception:
        return GalleryDesignDto(
            project_id=project_id,
            gallery_title=default_title,
            event_date_label=default_date,
        )


@router.get("/projects/{project_id}/gallery-design", response_model=GalleryDesignDto)
async def get_project_gallery_design(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> GalleryDesignDto:
    proj = await session.get(ProjectModel, project_id)
    row = await session.get(ProjectSettingsModel, project_id)
    return _parse_gallery_design(
        project_id, row.gallery_design_json if row else None, proj
    )


@router.put("/projects/{project_id}/gallery-design", response_model=GalleryDesignDto)
async def update_project_gallery_design(
    project_id: str,
    body: GalleryDesignUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> GalleryDesignDto:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(status_code=403, detail="Only studio creators or admins can edit gallery design.")
    proj = await _assert_project_access(session, actor, project_id, require_manage=True)
    now = datetime.now(timezone.utc)
    row = await session.get(ProjectSettingsModel, project_id)
    if row is None:
        row = ProjectSettingsModel(
            project_id=project_id,
            updated_at=now,
        )
        session.add(row)

    payload = body.model_dump()
    row.gallery_design_json = json.dumps(payload)
    row.allow_commenting = body.allow_guest_comments
    row.updated_at = now
    await session.commit()
    return _parse_gallery_design(project_id, row.gallery_design_json, proj)


@router.post(
    "/projects/{project_id}/gallery/send-to-client",
    response_model=SendGalleryToClientResponse,
    status_code=status.HTTP_201_CREATED,
)
async def send_gallery_to_client(
    project_id: UUID,
    body: SendGalleryToClientRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    shares_uc: Annotated[ManageGalleryShares, Depends(get_manage_shares)],
) -> SendGalleryToClientResponse:
    """Publish gallery live, release photos, generate share link, and message the customer."""
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(status_code=403, detail="Only studio creators or admins can send galleries.")

    proj = await _assert_project_access(session, actor, str(project_id), require_manage=True)

    now = datetime.now(timezone.utc)
    released_count = 0
    if body.release_all:
        asset_rows = list(
            await session.scalars(
                select(AssetModel).where(
                    AssetModel.project_id == str(project_id),
                    AssetModel.kind == "original",
                    AssetModel.released_at.is_(None),
                )
            )
        )
        for a in asset_rows:
            a.released_at = now
            released_count += 1

    # Mark gallery live and enable sharing on the project
    proj.allow_client_sharing = True
    if proj.stage in ("draft", "booked", "shooting", "editing"):
        proj.stage = "in_review"

    settings_row = await session.get(ProjectSettingsModel, str(project_id))
    if settings_row is None:
        settings_row = ProjectSettingsModel(project_id=str(project_id), updated_at=now)
        session.add(settings_row)
    current_design = _parse_gallery_design(
        str(project_id), settings_row.gallery_design_json, proj
    )
    updated_design = current_design.model_dump()
    updated_design["status"] = "live"
    settings_row.gallery_design_json = json.dumps(updated_design)
    settings_row.updated_at = now
    await session.commit()

    # Mint real share link via ManageGalleryShares
    issued = await shares_uc.create(
        project_id=project_id,
        actor=actor,
        label=body.share_label or "Client Gallery",
        asset_ids=None,
    )
    base = get_settings().public_base_url.rstrip("/")
    share_url = f"{base}/s/{issued.token}"

    # Drop a real-time message in the project's direct message thread for the customer
    customer_name = ""
    customer_email = ""
    if proj.customer_id:
        cust = await session.get(UserModel, proj.customer_id)
        if cust:
            customer_name = f"{cust.first_name} {cust.last_name}".strip()
            customer_email = cust.email

    note_prefix = body.message.strip() or (
        f"Your gallery for \"{proj.title}\" is now live! View your photographs and leave comments directly on any frame."
    )
    dm = DirectMessageModel(
        id=f"dm-{uuid4().hex[:12]}",
        project_id=str(project_id),
        project_title=proj.title,
        customer_id=proj.customer_id,
        customer_name=customer_name or "Client",
        customer_email=customer_email,
        sender_id=str(actor.id),
        sender_role=actor.role.value if actor.role.value in ("creator", "admin") else "creator",
        sender_name=actor.full_name or actor.email,
        body=f"{note_prefix}\n\nOpen Gallery: {share_url}",
        attachment_url=share_url,
        read_by_creator=True,
        read_by_customer=False,
        created_at=now,
    )
    session.add(dm)
    await session.commit()

    # Deliver live gallery-ready email to the client via the active EmailSender (Mailtrap)
    if customer_email:
        try:
            total_assets_count = await session.scalar(
                select(func.count(AssetModel.id)).where(
                    AssetModel.project_id == str(project_id),
                    AssetModel.kind == "original",
                )
            )
            await get_email_sender().send_gallery_ready(
                to=customer_email,
                first_name=(customer_name.split()[0] if customer_name else "there"),
                project_title=proj.title,
                photo_count=max(released_count, int(total_assets_count or 0)),
                gallery_url=share_url,
                note=body.message.strip() or None,
                hands_over_originals=(proj.watermark_policy == "never"),
                reply_to=actor.email,
            )
        except Exception:
            pass

    return SendGalleryToClientResponse(
        share_id=str(issued.share.id),
        share_url=share_url,
        released_count=released_count,
        status="live",
        notified_message_id=dm.id,
    )


# ── Creator Persisted Watermark Settings ─────────────────────────────────────


@router.get("/creators/me/watermark-settings")
async def get_my_watermark_settings(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    from app.infrastructure.models.creator_extras import CreatorWatermarkSettingModel

    row = await session.get(CreatorWatermarkSettingModel, str(actor.id))
    return {
        "config": dict(row.config_json) if row and isinstance(row.config_json, dict) else {},
        "updated_at": row.updated_at.isoformat() if row else None,
    }


@router.put("/creators/me/watermark-settings")
async def update_my_watermark_settings(
    body: dict,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    from app.infrastructure.models.creator_extras import CreatorWatermarkSettingModel

    now = datetime.now(timezone.utc)
    config = body.get("config") if isinstance(body.get("config"), dict) else body
    row = await session.get(CreatorWatermarkSettingModel, str(actor.id))
    if row is None:
        row = CreatorWatermarkSettingModel(
            user_id=str(actor.id),
            config_json=dict(config),
            updated_at=now,
        )
        session.add(row)
    else:
        row.config_json = dict(config)
        row.updated_at = now
    await session.commit()
    return {"config": dict(row.config_json), "updated_at": now.isoformat()}


# ── Synced Project Gallery Favorites (PostgreSQL) ────────────────────────────


@router.get("/projects/{project_id}/favorites")
async def list_project_favorites(
    project_id: UUID,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    from app.infrastructure.models.creator_extras import GalleryFavoriteModel

    proj = await session.get(ProjectModel, str(project_id))
    if proj is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if actor.role not in (UserRole.ADMIN, UserRole.COORDINATOR) and str(actor.id) not in (
        proj.creator_id,
        proj.customer_id,
    ):
        raise HTTPException(status_code=403, detail="Not permitted to view project favorites.")

    rows = list(
        await session.scalars(
            select(GalleryFavoriteModel).where(GalleryFavoriteModel.project_id == str(project_id))
        )
    )
    my_key = f"user:{actor.id}"
    my_asset_ids = [r.asset_id for r in rows if r.actor_key == my_key]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.asset_id] = counts.get(r.asset_id, 0) + 1
    return {
        "my_favorite_asset_ids": my_asset_ids,
        "favorite_counts": counts,
        "total_favorites": len(rows),
    }


@router.post("/projects/{project_id}/favorites/{asset_id}/toggle")
async def toggle_project_favorite(
    project_id: UUID,
    asset_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    from app.infrastructure.models.creator_extras import GalleryFavoriteModel

    proj = await session.get(ProjectModel, str(project_id))
    if proj is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if actor.role not in (UserRole.ADMIN, UserRole.COORDINATOR) and str(actor.id) not in (
        proj.creator_id,
        proj.customer_id,
    ):
        raise HTTPException(status_code=403, detail="Not permitted to update project favorites.")

    my_key = f"user:{actor.id}"
    existing = await session.scalar(
        select(GalleryFavoriteModel).where(
            GalleryFavoriteModel.project_id == str(project_id),
            GalleryFavoriteModel.asset_id == asset_id,
            GalleryFavoriteModel.actor_key == my_key,
        )
    )
    if existing is not None:
        await session.delete(existing)
        favorited = False
    else:
        session.add(
            GalleryFavoriteModel(
                id=f"fav-{uuid4().hex[:12]}",
                project_id=str(project_id),
                asset_id=asset_id,
                actor_key=my_key,
                actor_name=actor.full_name or actor.email,
                created_at=datetime.now(timezone.utc),
            )
        )
        favorited = True
    await session.commit()

    rows = list(
        await session.scalars(
            select(GalleryFavoriteModel).where(GalleryFavoriteModel.project_id == str(project_id))
        )
    )
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.asset_id] = counts.get(r.asset_id, 0) + 1
    return {
        "asset_id": asset_id,
        "favorited": favorited,
        "my_favorite_asset_ids": [r.asset_id for r in rows if r.actor_key == my_key],
        "favorite_counts": counts,
    }
