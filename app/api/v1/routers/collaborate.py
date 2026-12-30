"""Creator-to-Creator Collaborate (Partnerships) Router.

Dedicated workspace for creator-to-creator partnerships:
- Separate from creator-client `Messages` (`direct_messages`)
- Links both creators onto the SAME shared `ProjectModel` via `ProjectMemberModel` (no duplicates)
- Reuses Storage Vault (`MediaStorage`, `StoredObjectModel`, `StorageEventModel`) with lead-creator
  approval & client release gating (only approved files can be released as `AssetModel` to client)
- Syncs deposits, balances, and confirmed payouts directly into Billing & Reports
  (`CreatorExpenseModel` for lead creator payouts, `CollaborationPaymentModel` for collaborator income)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentActiveUserDep, OptionalStorageDep, get_email_sender
from app.core.config import get_settings
from app.domain.entities.user import UserRole
from app.domain.services.media_storage import MediaStorage
from app.infrastructure.database import get_session
from app.infrastructure.media.video_transcoder import (
    ffmpeg_available,
    is_video_filename,
    transcode_bytes_to_web_mp4,
)
from app.infrastructure.models.asset import AssetModel, StorageEventModel, StoredObjectModel
from app.infrastructure.models.creator_studio import CreatorStudioModel
from app.infrastructure.models.expense import CreatorExpenseModel
from app.infrastructure.models.partnerships import (
    CollaborationActivityModel,
    CollaborationFileModel,
    CollaborationMessageModel,
    CollaborationPaymentModel,
    CreatorCollaborationModel,
)
from app.infrastructure.models.project import ProjectMemberModel, ProjectModel
from app.infrastructure.models.subscription import CreatorSubscriptionModel
from app.infrastructure.models.user import UserModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/collaborate", tags=["collaborate"])

VALID_STATUSES = (
    "pending_request",
    "accepted",
    "in_progress",
    "awaiting_review",
    "completed",
    "cancelled",
)
VALID_PAYMENT_KINDS = ("deposit", "balance", "partial", "full")
VALID_PAYMENT_METHODS = ("bank_transfer", "card", "stripe", "cash", "other")
MAX_UPLOAD_BYTES = 150 * 1024 * 1024


# ── Pydantic Schemas ──────────────────────────────────────────────────────────


class ResponsibilityItemDto(BaseModel):
    id: str
    title: str
    assignee: Literal["lead", "collaborator", "both"] = "collaborator"
    done: bool = False


class CreatorSummaryDto(BaseModel):
    id: str
    name: str
    first_name: str
    email: str
    studio_name: str
    handle: str
    specialty: str
    location: str
    avatar_url: str | None = None
    initials: str
    subscription_plan_code: str = "starter"


class CollaborationMilestoneDto(BaseModel):
    key: str
    label: str
    state: Literal["done", "pending", "active"]


class CollaborationSummaryDto(BaseModel):
    id: str
    project_id: str | None = None
    project_title: str | None = None
    project_stage: str | None = None
    title: str
    job_type: str
    description: str
    lead_creator: CreatorSummaryDto
    collaborator: CreatorSummaryDto
    lead_role: str
    collaborator_role: str
    viewer_role: Literal["lead", "collaborator"]
    initiated_by_id: str
    responsibilities: list[ResponsibilityItemDto]
    shoot_date: str
    shoot_time: str
    location: str
    cover_url: str | None = None
    status: str
    agreed_fee_minor: int
    deposit_amount_minor: int
    deposit_paid_minor: int
    total_paid_minor: int
    confirmed_paid_minor: int
    balance_due_minor: int
    currency: str
    payment_status: str
    last_payment_at: datetime | None = None
    progress_percent: int
    milestones: list[CollaborationMilestoneDto]
    files_total: int
    files_pending_review: int
    files_approved: int
    files_released: int
    unread_messages: int
    last_message_preview: str | None = None
    last_message_at: datetime | None = None
    accepted_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CollaborationMessageDto(BaseModel):
    id: str
    collaboration_id: str
    sender_id: str
    sender_name: str
    sender_avatar_url: str | None = None
    sender_initials: str
    is_me: bool
    body: str
    attachment_url: str | None = None
    attachment_filename: str | None = None
    read_by_lead: bool
    read_by_collaborator: bool
    created_at: datetime


class CollaborationFileDto(BaseModel):
    id: str
    collaboration_id: str
    project_id: str | None = None
    uploader_id: str
    uploader_name: str
    uploader_role: str
    filename: str
    content_type: str
    byte_size: int
    assigned_category: str
    url: str | None = None
    download_url: str | None = None
    approval_status: str
    review_note: str
    reviewed_by_id: str | None = None
    reviewed_at: datetime | None = None
    released_to_client: bool
    released_asset_id: str | None = None
    released_at: datetime | None = None
    created_at: datetime


class CollaborationPaymentDto(BaseModel):
    id: str
    collaboration_id: str
    collaboration_title: str
    payer_id: str
    payer_name: str
    payee_id: str
    payee_name: str
    direction: Literal["income", "expense"]
    kind: str
    amount_minor: int
    currency: str
    method: str
    status: str
    reference: str
    note: str
    recorded_by_id: str
    accepted_by_id: str | None = None
    expense_id: str | None = None
    paid_at: datetime
    created_at: datetime


class CollaborationActivityDto(BaseModel):
    id: str
    collaboration_id: str
    actor_id: str
    actor_name: str
    kind: str
    summary: str
    created_at: datetime


class CollaboratorPartnerCardDto(BaseModel):
    creator: CreatorSummaryDto
    collaborations_count: int
    completed_count: int
    active_count: int
    total_volume_minor: int
    currency: str
    last_collaboration_title: str | None = None
    last_worked_at: datetime | None = None


class CollaborateDashboardKpiDto(BaseModel):
    active_collaborations: int
    pending_requests: int
    completed_jobs: int
    collaboration_income_minor: int
    collaboration_expenses_minor: int
    outstanding_receivable_minor: int
    outstanding_payable_minor: int
    currency: str = "GBP"


class CollaborateDashboardResponse(BaseModel):
    summary: CollaborateDashboardKpiDto
    collaborations: list[CollaborationSummaryDto]
    partners: list[CollaboratorPartnerCardDto]
    directory: list[CreatorSummaryDto]
    payments: list[CollaborationPaymentDto]


class CollaborationWorkspaceResponse(BaseModel):
    collaboration: CollaborationSummaryDto
    messages: list[CollaborationMessageDto]
    files: list[CollaborationFileDto]
    payments: list[CollaborationPaymentDto]
    activities: list[CollaborationActivityDto]


class CollaborationCreateRequest(BaseModel):
    collaborator_id: str
    project_id: str | None = None
    title: str = Field(min_length=2, max_length=240)
    job_type: str = Field(default="Photography & Videography", max_length=120)
    description: str = Field(default="", max_length=4000)
    lead_role: str = Field(default="Lead Creator", max_length=120)
    collaborator_role: str = Field(default="Second Shooter", max_length=120)
    responsibilities: list[ResponsibilityItemDto] = Field(default_factory=list)
    shoot_date: str = Field(default="", max_length=64)
    shoot_time: str = Field(default="", max_length=64)
    location: str = Field(default="", max_length=240)
    agreed_fee_minor: int = Field(default=0, ge=0, le=100_000_000)
    deposit_amount_minor: int = Field(default=0, ge=0, le=100_000_000)
    currency: str = Field(default="GBP", min_length=3, max_length=10)
    initial_message: str = Field(default="", max_length=2000)


class CollaborationRespondRequest(BaseModel):
    action: Literal["accept", "decline"]
    note: str = Field(default="", max_length=1000)


class CollaborationUpdateRequest(BaseModel):
    status: Literal[
        "pending_request",
        "accepted",
        "in_progress",
        "awaiting_review",
        "completed",
        "cancelled",
    ] | None = None
    title: str | None = Field(default=None, min_length=2, max_length=240)
    job_type: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=4000)
    lead_role: str | None = Field(default=None, max_length=120)
    collaborator_role: str | None = Field(default=None, max_length=120)
    responsibilities: list[ResponsibilityItemDto] | None = None
    shoot_date: str | None = Field(default=None, max_length=64)
    shoot_time: str | None = Field(default=None, max_length=64)
    location: str | None = Field(default=None, max_length=240)
    agreed_fee_minor: int | None = Field(default=None, ge=0, le=100_000_000)
    deposit_amount_minor: int | None = Field(default=None, ge=0, le=100_000_000)


class CollaborationMessageCreateRequest(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class CollaborationFileReviewRequest(BaseModel):
    action: Literal["approve", "request_revision"]
    note: str = Field(default="", max_length=1000)


class CollaborationPaymentCreateRequest(BaseModel):
    kind: Literal["deposit", "balance", "partial", "full"] = "deposit"
    amount_minor: int = Field(gt=0, le=100_000_000)
    method: Literal["bank_transfer", "card", "stripe", "cash", "other"] = "bank_transfer"
    reference: str = Field(default="", max_length=160)
    note: str = Field(default="", max_length=1000)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _require_creator(actor: CurrentActiveUserDep) -> None:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Collaborate is only available to Cabmora creators.",
        )


def _initials(name: str) -> str:
    parts = [p for p in (name or "").strip().split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "CM"


def _fmt_money(minor: int, currency: str = "GBP") -> str:
    sym = "£" if currency == "GBP" else ("€" if currency == "EUR" else "$")
    return f"{sym}{minor / 100:,.2f}"


async def _presign_optional(
    storage: MediaStorage | None,
    key: str | None,
    *,
    content_type: str | None = None,
    as_filename: str | None = None,
    check_exists: bool = False,
) -> str | None:
    if not storage or not key:
        return None
    try:
        if check_exists:
            size = await storage.exists(key=key)
            if size is None:
                return None
        return await storage.presign_download(
            key=key,
            expires_in=3600,
            as_filename=as_filename,
            content_type=content_type,
        )
    except Exception:
        return None


def _parse_responsibilities(raw: str | None) -> list[ResponsibilityItemDto]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            return []
        out: list[ResponsibilityItemDto] = []
        for idx, item in enumerate(data):
            if isinstance(item, dict) and item.get("title"):
                assignee = item.get("assignee", "collaborator")
                if assignee not in ("lead", "collaborator", "both"):
                    assignee = "collaborator"
                out.append(
                    ResponsibilityItemDto(
                        id=str(item.get("id") or f"resp-{idx + 1}"),
                        title=str(item["title"]),
                        assignee=assignee,
                        done=bool(item.get("done", False)),
                    )
                )
        return out
    except Exception:
        return []


def _recompute_payment_status(
    collab: CreatorCollaborationModel,
    payments: list[CollaborationPaymentModel],
) -> tuple[int, int, int, int, str]:
    """Return (deposit_paid_minor, total_paid_minor, confirmed_paid_minor, balance_due_minor, payment_status)."""
    deposit_paid = sum(int(p.amount_minor or 0) for p in payments if p.kind == "deposit")
    total_paid = sum(int(p.amount_minor or 0) for p in payments)
    confirmed_paid = sum(
        int(p.amount_minor or 0) for p in payments if p.status == "confirmed"
    )
    agreed = int(collab.agreed_fee_minor or 0)
    balance_due = max(0, agreed - total_paid)

    if total_paid <= 0:
        p_status = "unpaid"
    elif agreed > 0 and total_paid >= agreed:
        p_status = "paid"
    elif deposit_paid > 0 and total_paid == deposit_paid:
        p_status = "deposit_paid"
    else:
        p_status = "partially_paid"

    return deposit_paid, total_paid, confirmed_paid, balance_due, p_status


def _compute_progress(
    collab: CreatorCollaborationModel,
    responsibilities: list[ResponsibilityItemDto],
    files: list[CollaborationFileModel],
) -> tuple[int, list[CollaborationMilestoneDto]]:
    total_files = len(files)
    approved_files = sum(1 for f in files if f.approval_status == "approved")
    pending_files = sum(1 for f in files if f.approval_status == "pending_review")
    released_files = sum(1 for f in files if f.released_to_client)

    is_completed = collab.status == "completed"
    is_cancelled = collab.status == "cancelled"
    is_pending_req = collab.status == "pending_request"

    files_state: Literal["done", "pending", "active"] = (
        "done" if (total_files > 0 or is_completed) else ("active" if not is_pending_req and not is_cancelled else "pending")
    )
    review_state: Literal["done", "pending", "active"] = (
        "done"
        if (is_completed or (approved_files > 0 and pending_files == 0))
        else ("active" if pending_files > 0 or collab.status == "awaiting_review" else "pending")
    )
    sharing_state: Literal["done", "pending", "active"] = (
        "done"
        if (is_completed or released_files > 0)
        else ("active" if approved_files > 0 else "pending")
    )

    milestones = [
        CollaborationMilestoneDto(
            key="files_uploaded",
            label="Files Uploaded" if total_files > 0 or is_completed else "Awaiting Uploads",
            state=files_state,
        ),
        CollaborationMilestoneDto(
            key="review",
            label=(
                "Files Approved"
                if review_state == "done"
                else ("Review Pending" if pending_files > 0 else "Lead Review")
            ),
            state=review_state,
        ),
        CollaborationMilestoneDto(
            key="sharing",
            label=(
                "Released to Client"
                if released_files > 0 or is_completed
                else "Sharing with Client"
            ),
            state=sharing_state,
        ),
    ]

    if is_cancelled:
        return 0, milestones
    if is_completed:
        return 100, milestones
    if is_pending_req:
        return 10, milestones

    score = 25  # Accepted
    if collab.status in ("in_progress", "awaiting_review"):
        score += 15
    if responsibilities:
        done_ratio = sum(1 for r in responsibilities if r.done) / len(responsibilities)
        score += round(done_ratio * 15)
    if total_files > 0:
        score += 15
    if approved_files > 0:
        score += 15
    if released_files > 0:
        score += 10
    return min(95, score), milestones


async def _load_creator_summaries(
    session: AsyncSession,
    storage: MediaStorage | None,
    user_ids: set[str],
) -> dict[str, CreatorSummaryDto]:
    if not user_ids:
        return {}
    users = list(await session.scalars(select(UserModel).where(UserModel.id.in_(user_ids))))
    studios = list(
        await session.scalars(
            select(CreatorStudioModel).where(CreatorStudioModel.user_id.in_(user_ids))
        )
    )
    subs = list(
        await session.scalars(
            select(CreatorSubscriptionModel).where(
                CreatorSubscriptionModel.creator_id.in_(user_ids)
            )
        )
    )
    studio_by_uid = {s.user_id: s for s in studios}
    sub_by_uid = {s.creator_id: s.plan_code for s in subs}

    result: dict[str, CreatorSummaryDto] = {}
    for u in users:
        st = studio_by_uid.get(u.id)
        full_name = f"{u.first_name or ''} {u.last_name or ''}".strip() or u.email
        avatar_url = await _presign_optional(storage, u.avatar_key, check_exists=True)
        result[u.id] = CreatorSummaryDto(
            id=u.id,
            name=full_name,
            first_name=u.first_name or full_name.split()[0],
            email=u.email,
            studio_name=(st.studio_name if st and st.studio_name else full_name),
            handle=(st.handle if st and st.handle else (u.first_name or "creator").lower()),
            specialty=(st.specialty if st and st.specialty else "Photography & Videography"),
            location=(st.location if st and st.location else "United Kingdom"),
            avatar_url=avatar_url,
            initials=_initials(full_name),
            subscription_plan_code=sub_by_uid.get(u.id, "starter"),
        )
    return result


async def _log_activity(
    session: AsyncSession,
    *,
    collaboration_id: str,
    actor: CurrentActiveUserDep,
    kind: str,
    summary: str,
) -> None:
    session.add(
        CollaborationActivityModel(
            id=str(uuid4()),
            collaboration_id=collaboration_id,
            actor_id=str(actor.id),
            actor_name=actor.full_name,
            kind=kind,
            summary=summary,
            created_at=datetime.now(timezone.utc),
        )
    )


async def _get_collab_for_actor(
    session: AsyncSession,
    collab_id: str,
    actor: CurrentActiveUserDep,
) -> CreatorCollaborationModel:
    collab = await session.get(CreatorCollaborationModel, collab_id)
    if collab is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Collaboration not found.",
        )
    uid = str(actor.id)
    if (
        actor.role is not UserRole.ADMIN
        and collab.lead_creator_id != uid
        and collab.collaborator_id != uid
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this collaboration.",
        )
    return collab


async def _build_summary_dto(
    collab: CreatorCollaborationModel,
    *,
    viewer_id: str,
    creators_map: dict[str, CreatorSummaryDto],
    projects_map: dict[str, ProjectModel],
    files_by_collab: dict[str, list[CollaborationFileModel]],
    payments_by_collab: dict[str, list[CollaborationPaymentModel]],
    messages_by_collab: dict[str, list[CollaborationMessageModel]],
    storage: MediaStorage | None,
) -> CollaborationSummaryDto:
    fallback_lead = CreatorSummaryDto(
        id=collab.lead_creator_id,
        name="Lead Creator",
        first_name="Lead",
        email="",
        studio_name="Cabmora Studio",
        handle="lead",
        specialty="Photography & Videography",
        location="",
        initials="LC",
    )
    fallback_partner = CreatorSummaryDto(
        id=collab.collaborator_id,
        name="Collaborator",
        first_name="Partner",
        email="",
        studio_name="Cabmora Creator",
        handle="partner",
        specialty="Photography & Videography",
        location="",
        initials="CR",
    )
    lead_dto = creators_map.get(collab.lead_creator_id, fallback_lead)
    partner_dto = creators_map.get(collab.collaborator_id, fallback_partner)

    c_files = files_by_collab.get(collab.id, [])
    c_payments = payments_by_collab.get(collab.id, [])
    c_messages = messages_by_collab.get(collab.id, [])

    dep_paid, total_paid, conf_paid, balance_due, p_status = _recompute_payment_status(
        collab, c_payments
    )
    responsibilities = _parse_responsibilities(collab.responsibilities_json)
    progress_pct, milestones = _compute_progress(collab, responsibilities, c_files)

    viewer_role: Literal["lead", "collaborator"] = (
        "lead" if collab.lead_creator_id == viewer_id else "collaborator"
    )
    unread_count = 0
    for m in c_messages:
        if m.sender_id == viewer_id:
            continue
        if viewer_role == "lead" and not m.read_by_lead:
            unread_count += 1
        elif viewer_role == "collaborator" and not m.read_by_collaborator:
            unread_count += 1

    last_msg = c_messages[-1] if c_messages else None
    last_pay = max((p.paid_at for p in c_payments), default=None)

    # Pick cover from explicit cover_storage_key OR first uploaded image file
    cover_key = collab.cover_storage_key
    if not cover_key:
        for f in c_files:
            if (f.content_type or "").startswith("image/"):
                cover_key = f.storage_key
                break
    cover_url = await _presign_optional(storage, cover_key)

    proj = projects_map.get(collab.project_id) if collab.project_id else None

    return CollaborationSummaryDto(
        id=collab.id,
        project_id=collab.project_id,
        project_title=proj.title if proj else None,
        project_stage=proj.stage if proj else None,
        title=collab.title,
        job_type=collab.job_type or "Photography & Videography",
        description=collab.description or "",
        lead_creator=lead_dto,
        collaborator=partner_dto,
        lead_role=collab.lead_role or "Lead Creator",
        collaborator_role=collab.collaborator_role or "Second Shooter",
        viewer_role=viewer_role,
        initiated_by_id=collab.initiated_by_id,
        responsibilities=responsibilities,
        shoot_date=collab.shoot_date or "",
        shoot_time=collab.shoot_time or "",
        location=collab.location or "",
        cover_url=cover_url,
        status=collab.status or "pending_request",
        agreed_fee_minor=int(collab.agreed_fee_minor or 0),
        deposit_amount_minor=int(collab.deposit_amount_minor or 0),
        deposit_paid_minor=dep_paid,
        total_paid_minor=total_paid,
        confirmed_paid_minor=conf_paid,
        balance_due_minor=balance_due,
        currency=collab.currency or "GBP",
        payment_status=p_status,
        last_payment_at=last_pay,
        progress_percent=progress_pct,
        milestones=milestones,
        files_total=len(c_files),
        files_pending_review=sum(1 for f in c_files if f.approval_status == "pending_review"),
        files_approved=sum(1 for f in c_files if f.approval_status == "approved"),
        files_released=sum(1 for f in c_files if f.released_to_client),
        unread_messages=unread_count,
        last_message_preview=(
            (last_msg.body[:90] if last_msg.body else f"Attachment: {last_msg.attachment_filename}")
            if last_msg
            else None
        ),
        last_message_at=last_msg.created_at if last_msg else None,
        accepted_at=collab.accepted_at,
        completed_at=collab.completed_at,
        created_at=collab.created_at,
        updated_at=collab.updated_at,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("/dashboard", response_model=CollaborateDashboardResponse)
async def get_collaborate_dashboard(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborateDashboardResponse:
    _require_creator(actor)
    uid = str(actor.id)

    collabs = list(
        await session.scalars(
            select(CreatorCollaborationModel)
            .where(
                or_(
                    CreatorCollaborationModel.lead_creator_id == uid,
                    CreatorCollaborationModel.collaborator_id == uid,
                )
            )
            .order_by(desc(CreatorCollaborationModel.updated_at))
        )
    )
    collab_ids = [c.id for c in collabs]
    project_ids = {c.project_id for c in collabs if c.project_id}

    # Fetch creator directory (all active creators excluding self)
    dir_users = list(
        await session.scalars(
            select(UserModel)
            .where(
                UserModel.id != uid,
                UserModel.role.in_([UserRole.CREATOR.value, UserRole.ADMIN.value]),
                UserModel.status == "active",
            )
            .order_by(UserModel.first_name, UserModel.last_name)
            .limit(60)
        )
    )

    all_user_ids: set[str] = {uid}
    for c in collabs:
        all_user_ids.add(c.lead_creator_id)
        all_user_ids.add(c.collaborator_id)
    for u in dir_users:
        all_user_ids.add(u.id)

    creators_map = await _load_creator_summaries(session, storage, all_user_ids)

    projects_map: dict[str, ProjectModel] = {}
    if project_ids:
        proj_rows = list(
            await session.scalars(select(ProjectModel).where(ProjectModel.id.in_(project_ids)))
        )
        projects_map = {p.id: p for p in proj_rows}

    files_by_collab: dict[str, list[CollaborationFileModel]] = {}
    payments_by_collab: dict[str, list[CollaborationPaymentModel]] = {}
    messages_by_collab: dict[str, list[CollaborationMessageModel]] = {}
    all_payments: list[CollaborationPaymentModel] = []

    if collab_ids:
        all_files = list(
            await session.scalars(
                select(CollaborationFileModel)
                .where(CollaborationFileModel.collaboration_id.in_(collab_ids))
                .order_by(CollaborationFileModel.created_at)
            )
        )
        for f in all_files:
            files_by_collab.setdefault(f.collaboration_id, []).append(f)

        all_payments = list(
            await session.scalars(
                select(CollaborationPaymentModel)
                .where(CollaborationPaymentModel.collaboration_id.in_(collab_ids))
                .order_by(desc(CollaborationPaymentModel.paid_at))
            )
        )
        for p in all_payments:
            payments_by_collab.setdefault(p.collaboration_id, []).append(p)

        all_messages = list(
            await session.scalars(
                select(CollaborationMessageModel)
                .where(CollaborationMessageModel.collaboration_id.in_(collab_ids))
                .order_by(CollaborationMessageModel.created_at)
            )
        )
        for m in all_messages:
            messages_by_collab.setdefault(m.collaboration_id, []).append(m)

    collab_dtos: list[CollaborationSummaryDto] = []
    collab_title_by_id: dict[str, str] = {}
    for c in collabs:
        collab_title_by_id[c.id] = c.title
        collab_dtos.append(
            await _build_summary_dto(
                c,
                viewer_id=uid,
                creators_map=creators_map,
                projects_map=projects_map,
                files_by_collab=files_by_collab,
                payments_by_collab=payments_by_collab,
                messages_by_collab=messages_by_collab,
                storage=storage,
            )
        )

    # KPI aggregations
    active_count = sum(
        1 for c in collab_dtos if c.status in ("accepted", "in_progress", "awaiting_review")
    )
    pending_count = sum(1 for c in collab_dtos if c.status == "pending_request")
    completed_count = sum(1 for c in collab_dtos if c.status == "completed")

    collab_income_minor = sum(
        int(p.amount_minor or 0) for p in all_payments if p.payee_id == uid
    )
    collab_expenses_minor = sum(
        int(p.amount_minor or 0) for p in all_payments if p.payer_id == uid
    )
    outstanding_receivable = sum(
        c.balance_due_minor
        for c in collab_dtos
        if c.viewer_role == "collaborator" and c.status not in ("cancelled", "pending_request")
    )
    outstanding_payable = sum(
        c.balance_due_minor
        for c in collab_dtos
        if c.viewer_role == "lead" and c.status not in ("cancelled", "pending_request")
    )

    # Build payment ledger DTOs
    payment_dtos: list[CollaborationPaymentDto] = []
    for p in all_payments:
        payer = creators_map.get(p.payer_id)
        payee = creators_map.get(p.payee_id)
        payment_dtos.append(
            CollaborationPaymentDto(
                id=p.id,
                collaboration_id=p.collaboration_id,
                collaboration_title=collab_title_by_id.get(p.collaboration_id, "Collaboration"),
                payer_id=p.payer_id,
                payer_name=payer.name if payer else "Lead Creator",
                payee_id=p.payee_id,
                payee_name=payee.name if payee else "Collaborator",
                direction="income" if p.payee_id == uid else "expense",
                kind=p.kind,
                amount_minor=int(p.amount_minor or 0),
                currency=p.currency or "GBP",
                method=p.method or "bank_transfer",
                status=p.status or "recorded",
                reference=p.reference or "",
                note=p.note or "",
                recorded_by_id=p.recorded_by_id,
                accepted_by_id=p.accepted_by_id,
                expense_id=p.expense_id,
                paid_at=p.paid_at,
                created_at=p.created_at,
            )
        )

    # Aggregate unique partners
    partner_stats: dict[str, dict] = {}
    for c in collab_dtos:
        other = c.collaborator if c.viewer_role == "lead" else c.lead_creator
        st = partner_stats.get(other.id)
        if not st:
            st = {
                "creator": other,
                "count": 0,
                "completed": 0,
                "active": 0,
                "volume": 0,
                "currency": c.currency,
                "last_title": c.title,
                "last_at": c.updated_at,
            }
            partner_stats[other.id] = st
        st["count"] += 1
        if c.status == "completed":
            st["completed"] += 1
        if c.status in ("accepted", "in_progress", "awaiting_review"):
            st["active"] += 1
        st["volume"] += c.agreed_fee_minor
        if c.updated_at and (st["last_at"] is None or c.updated_at > st["last_at"]):
            st["last_at"] = c.updated_at
            st["last_title"] = c.title

    partners = [
        CollaboratorPartnerCardDto(
            creator=v["creator"],
            collaborations_count=v["count"],
            completed_count=v["completed"],
            active_count=v["active"],
            total_volume_minor=v["volume"],
            currency=v["currency"],
            last_collaboration_title=v["last_title"],
            last_worked_at=v["last_at"],
        )
        for v in sorted(
            partner_stats.values(),
            key=lambda x: x["last_at"] or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
    ]

    directory = [creators_map[u.id] for u in dir_users if u.id in creators_map]

    return CollaborateDashboardResponse(
        summary=CollaborateDashboardKpiDto(
            active_collaborations=active_count,
            pending_requests=pending_count,
            completed_jobs=completed_count,
            collaboration_income_minor=collab_income_minor,
            collaboration_expenses_minor=collab_expenses_minor,
            outstanding_receivable_minor=outstanding_receivable,
            outstanding_payable_minor=outstanding_payable,
            currency="GBP",
        ),
        collaborations=collab_dtos,
        partners=partners,
        directory=directory,
        payments=payment_dtos,
    )


@router.get("/creators", response_model=list[CreatorSummaryDto])
async def search_collaborate_creators(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
    q: str = Query(default="", max_length=120),
) -> list[CreatorSummaryDto]:
    _require_creator(actor)
    uid = str(actor.id)
    users = list(
        await session.scalars(
            select(UserModel)
            .where(
                UserModel.id != uid,
                UserModel.role.in_([UserRole.CREATOR.value, UserRole.ADMIN.value]),
                UserModel.status == "active",
            )
            .order_by(UserModel.first_name, UserModel.last_name)
            .limit(80)
        )
    )
    summaries = await _load_creator_summaries(session, storage, {u.id for u in users})
    term = q.strip().lower()
    out: list[CreatorSummaryDto] = []
    for u in users:
        dto = summaries.get(u.id)
        if not dto:
            continue
        if term:
            hay = f"{dto.name} {dto.studio_name} {dto.handle} {dto.specialty} {dto.location} {dto.email}".lower()
            if term not in hay:
                continue
        out.append(dto)
    return out


@router.post("", response_model=CollaborationSummaryDto, status_code=status.HTTP_201_CREATED)
async def create_collaboration(
    req: CollaborationCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationSummaryDto:
    _require_creator(actor)
    uid = str(actor.id)

    if req.collaborator_id == uid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot invite yourself to a collaboration.",
        )

    target_user = await session.get(UserModel, req.collaborator_id)
    if target_user is None or target_user.role == UserRole.CUSTOMER.value:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Selected collaborator was not found.",
        )

    project: ProjectModel | None = None
    if req.project_id:
        project = await session.get(ProjectModel, req.project_id)
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Selected project was not found.",
            )
        if actor.role is not UserRole.ADMIN and project.creator_id != uid:
            member = await session.get(
                ProjectMemberModel, {"project_id": project.id, "user_id": uid}
            )
            if member is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You can only link your own studio projects to a collaboration.",
                )

    now = datetime.now(timezone.utc)
    collab_id = str(uuid4())

    shoot_date = req.shoot_date.strip()
    if not shoot_date and project and project.event_date:
        shoot_date = project.event_date.strftime("%-d %b %Y")
    location = req.location.strip()
    if not location and project and project.location:
        location = project.location

    resp_list = req.responsibilities or [
        ResponsibilityItemDto(
            id="resp-1",
            title=f"Lead direction & client delivery ({req.lead_role})",
            assignee="lead",
            done=False,
        ),
        ResponsibilityItemDto(
            id="resp-2",
            title=f"Shoot coverage & assigned file uploads ({req.collaborator_role})",
            assignee="collaborator",
            done=False,
        ),
    ]

    collab = CreatorCollaborationModel(
        id=collab_id,
        project_id=project.id if project else None,
        lead_creator_id=uid,
        collaborator_id=target_user.id,
        initiated_by_id=uid,
        title=req.title.strip(),
        job_type=req.job_type.strip() or "Photography & Videography",
        description=req.description.strip(),
        lead_role=req.lead_role.strip() or "Lead Creator",
        collaborator_role=req.collaborator_role.strip() or "Second Shooter",
        responsibilities_json=json.dumps([r.model_dump() for r in resp_list]),
        shoot_date=shoot_date,
        shoot_time=req.shoot_time.strip(),
        location=location,
        status="pending_request",
        agreed_fee_minor=req.agreed_fee_minor,
        deposit_amount_minor=min(req.deposit_amount_minor, req.agreed_fee_minor)
        if req.agreed_fee_minor > 0
        else req.deposit_amount_minor,
        currency=(req.currency or "GBP").upper(),
        payment_status="unpaid",
        created_at=now,
        updated_at=now,
    )
    session.add(collab)

    if req.initial_message.strip():
        session.add(
            CollaborationMessageModel(
                id=str(uuid4()),
                collaboration_id=collab_id,
                sender_id=uid,
                sender_name=actor.full_name,
                body=req.initial_message.strip(),
                read_by_lead=True,
                read_by_collaborator=False,
                created_at=now,
            )
        )

    await _log_activity(
        session,
        collaboration_id=collab_id,
        actor=actor,
        kind="request_sent",
        summary=f"Sent collaboration request to {target_user.first_name} {target_user.last_name} as {collab.collaborator_role} ({_fmt_money(collab.agreed_fee_minor, collab.currency)}).",
    )
    await session.commit()

    # Notify invited creator directly at their personal email with Reply-To set to lead creator
    try:
        sender = get_email_sender()
        base_url = (get_settings().public_base_url or "").rstrip("/")
        await sender.send_collaboration_request(
            to=target_user.email,
            recipient_first_name=target_user.first_name or "Creator",
            requester_name=actor.full_name,
            requester_role=collab.lead_role,
            project_title=collab.title,
            proposed_role=collab.collaborator_role,
            proposed_date=collab.shoot_date or "TBD",
            budget_or_split=_fmt_money(collab.agreed_fee_minor, collab.currency),
            message=req.initial_message.strip() or collab.description or "Let's collaborate on this shoot!",
            community_url=f"{base_url}/collaborate/{collab_id}" if base_url else "/collaborate",
            reply_to=actor.email,
        )
    except Exception:
        logger.warning("Could not send collaboration request email for %s", collab_id)

    creators_map = await _load_creator_summaries(session, storage, {uid, target_user.id})
    projects_map = {project.id: project} if project else {}
    return await _build_summary_dto(
        collab,
        viewer_id=uid,
        creators_map=creators_map,
        projects_map=projects_map,
        files_by_collab={},
        payments_by_collab={},
        messages_by_collab={},
        storage=storage,
    )


@router.get("/{collab_id}", response_model=CollaborationWorkspaceResponse)
async def get_collaboration_workspace(
    collab_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationWorkspaceResponse:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    creators_map = await _load_creator_summaries(
        session, storage, {collab.lead_creator_id, collab.collaborator_id, uid}
    )
    projects_map: dict[str, ProjectModel] = {}
    if collab.project_id:
        proj = await session.get(ProjectModel, collab.project_id)
        if proj:
            projects_map[proj.id] = proj

    msg_rows = list(
        await session.scalars(
            select(CollaborationMessageModel)
            .where(CollaborationMessageModel.collaboration_id == collab.id)
            .order_by(CollaborationMessageModel.created_at)
        )
    )
    file_rows = list(
        await session.scalars(
            select(CollaborationFileModel)
            .where(CollaborationFileModel.collaboration_id == collab.id)
            .order_by(desc(CollaborationFileModel.created_at))
        )
    )
    pay_rows = list(
        await session.scalars(
            select(CollaborationPaymentModel)
            .where(CollaborationPaymentModel.collaboration_id == collab.id)
            .order_by(desc(CollaborationPaymentModel.paid_at))
        )
    )
    act_rows = list(
        await session.scalars(
            select(CollaborationActivityModel)
            .where(CollaborationActivityModel.collaboration_id == collab.id)
            .order_by(desc(CollaborationActivityModel.created_at))
            .limit(80)
        )
    )

    summary = await _build_summary_dto(
        collab,
        viewer_id=uid,
        creators_map=creators_map,
        projects_map=projects_map,
        files_by_collab={collab.id: file_rows},
        payments_by_collab={collab.id: pay_rows},
        messages_by_collab={collab.id: msg_rows},
        storage=storage,
    )

    messages_dto: list[CollaborationMessageDto] = []
    for m in msg_rows:
        sender_info = creators_map.get(m.sender_id)
        att_url = await _presign_optional(storage, m.attachment_storage_key)
        messages_dto.append(
            CollaborationMessageDto(
                id=m.id,
                collaboration_id=m.collaboration_id,
                sender_id=m.sender_id,
                sender_name=m.sender_name,
                sender_avatar_url=sender_info.avatar_url if sender_info else None,
                sender_initials=sender_info.initials if sender_info else _initials(m.sender_name),
                is_me=(m.sender_id == uid),
                body=m.body,
                attachment_url=att_url,
                attachment_filename=m.attachment_filename,
                read_by_lead=m.read_by_lead,
                read_by_collaborator=m.read_by_collaborator,
                created_at=m.created_at,
            )
        )

    files_dto: list[CollaborationFileDto] = []
    for f in file_rows:
        view_url = await _presign_optional(
            storage, f.storage_key, content_type=f.content_type or None
        )
        dl_url = await _presign_optional(
            storage, f.storage_key, as_filename=f.filename
        )
        files_dto.append(
            CollaborationFileDto(
                id=f.id,
                collaboration_id=f.collaboration_id,
                project_id=f.project_id,
                uploader_id=f.uploader_id,
                uploader_name=f.uploader_name,
                uploader_role=f.uploader_role,
                filename=f.filename,
                content_type=f.content_type,
                byte_size=int(f.byte_size or 0),
                assigned_category=f.assigned_category or "Deliverables",
                url=view_url,
                download_url=dl_url,
                approval_status=f.approval_status,
                review_note=f.review_note or "",
                reviewed_by_id=f.reviewed_by_id,
                reviewed_at=f.reviewed_at,
                released_to_client=bool(f.released_to_client),
                released_asset_id=f.released_asset_id,
                released_at=f.released_at,
                created_at=f.created_at,
            )
        )

    payments_dto: list[CollaborationPaymentDto] = []
    for p in pay_rows:
        payer = creators_map.get(p.payer_id)
        payee = creators_map.get(p.payee_id)
        payments_dto.append(
            CollaborationPaymentDto(
                id=p.id,
                collaboration_id=p.collaboration_id,
                collaboration_title=collab.title,
                payer_id=p.payer_id,
                payer_name=payer.name if payer else "Lead Creator",
                payee_id=p.payee_id,
                payee_name=payee.name if payee else "Collaborator",
                direction="income" if p.payee_id == uid else "expense",
                kind=p.kind,
                amount_minor=int(p.amount_minor or 0),
                currency=p.currency or "GBP",
                method=p.method or "bank_transfer",
                status=p.status or "recorded",
                reference=p.reference or "",
                note=p.note or "",
                recorded_by_id=p.recorded_by_id,
                accepted_by_id=p.accepted_by_id,
                expense_id=p.expense_id,
                paid_at=p.paid_at,
                created_at=p.created_at,
            )
        )

    activities_dto = [
        CollaborationActivityDto(
            id=a.id,
            collaboration_id=a.collaboration_id,
            actor_id=a.actor_id,
            actor_name=a.actor_name,
            kind=a.kind,
            summary=a.summary,
            created_at=a.created_at,
        )
        for a in act_rows
    ]

    return CollaborationWorkspaceResponse(
        collaboration=summary,
        messages=messages_dto,
        files=files_dto,
        payments=payments_dto,
        activities=activities_dto,
    )


@router.post("/{collab_id}/respond", response_model=CollaborationWorkspaceResponse)
async def respond_to_collaboration(
    collab_id: str,
    req: CollaborationRespondRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationWorkspaceResponse:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    if collab.status != "pending_request":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This collaboration request has already been responded to.",
        )
    if actor.role is not UserRole.ADMIN and collab.collaborator_id != uid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the invited collaborator can accept or decline this request.",
        )

    now = datetime.now(timezone.utc)
    if req.action == "accept":
        collab.status = "accepted"
        collab.accepted_at = now
        collab.updated_at = now

        # Grant collaborator access to the EXACT SAME shared project (no duplicates!)
        if collab.project_id:
            existing_member = await session.get(
                ProjectMemberModel,
                {"project_id": collab.project_id, "user_id": collab.collaborator_id},
            )
            if existing_member is None:
                session.add(
                    ProjectMemberModel(
                        project_id=collab.project_id,
                        user_id=collab.collaborator_id,
                        added_at=now,
                    )
                )

        # Auto-create private starter message so chat is live immediately
        welcome_body = (
            req.note.strip()
            if req.note.strip()
            else f"Hi! I've accepted the {collab.collaborator_role} collaboration for {collab.title}. Let's confirm the shoot details!"
        )
        session.add(
            CollaborationMessageModel(
                id=str(uuid4()),
                collaboration_id=collab.id,
                sender_id=uid,
                sender_name=actor.full_name,
                body=welcome_body,
                read_by_lead=False,
                read_by_collaborator=True,
                created_at=now,
            )
        )
        await _log_activity(
            session,
            collaboration_id=collab.id,
            actor=actor,
            kind="request_accepted",
            summary=f"{actor.full_name} accepted the collaboration request. Private chat & shared workspace activated.",
        )
    else:
        collab.status = "cancelled"
        collab.updated_at = now
        await _log_activity(
            session,
            collaboration_id=collab.id,
            actor=actor,
            kind="request_declined",
            summary=f"{actor.full_name} declined the collaboration request."
            + (f" Note: {req.note.strip()}" if req.note.strip() else ""),
        )

    await session.commit()

    # Notify lead creator directly at their personal email
    try:
        lead_user = await session.get(UserModel, collab.lead_creator_id)
        if lead_user:
            base_url = (get_settings().public_base_url or "").rstrip("/")
            await get_email_sender().send_collaboration_response(
                to=lead_user.email,
                recipient_first_name=lead_user.first_name or "Creator",
                creator_name=actor.full_name,
                project_title=collab.title,
                proposed_role=collab.collaborator_role,
                status="accepted" if req.action == "accept" else "declined",
                community_url=f"{base_url}/collaborate/{collab.id}" if base_url else "/collaborate",
                reply_to=actor.email,
            )
    except Exception:
        logger.warning("Could not send collaboration response email for %s", collab.id)

    return await get_collaboration_workspace(collab_id, actor, session, storage)


@router.patch("/{collab_id}", response_model=CollaborationWorkspaceResponse)
async def update_collaboration(
    collab_id: str,
    req: CollaborationUpdateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationWorkspaceResponse:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)
    is_lead = actor.role is UserRole.ADMIN or collab.lead_creator_id == uid
    now = datetime.now(timezone.utc)

    changes: list[str] = []

    if req.status is not None and req.status != collab.status:
        if req.status in ("completed", "cancelled") and not is_lead:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the lead creator can mark a collaboration as completed or cancelled.",
            )
        old_status = collab.status
        collab.status = req.status
        if req.status == "completed":
            collab.completed_at = now
        changes.append(
            f"Status changed from {old_status.replace('_', ' ').title()} to {req.status.replace('_', ' ').title()}"
        )

    if req.title is not None and is_lead:
        collab.title = req.title.strip()
    if req.job_type is not None and is_lead:
        collab.job_type = req.job_type.strip()
    if req.description is not None and is_lead:
        collab.description = req.description.strip()
    if req.lead_role is not None and is_lead:
        collab.lead_role = req.lead_role.strip()
    if req.collaborator_role is not None and is_lead:
        collab.collaborator_role = req.collaborator_role.strip()
    if req.shoot_date is not None and is_lead:
        collab.shoot_date = req.shoot_date.strip()
    if req.shoot_time is not None and is_lead:
        collab.shoot_time = req.shoot_time.strip()
    if req.location is not None and is_lead:
        collab.location = req.location.strip()
    if req.agreed_fee_minor is not None and is_lead:
        collab.agreed_fee_minor = req.agreed_fee_minor
        changes.append(f"Agreed fee updated to {_fmt_money(req.agreed_fee_minor, collab.currency)}")
    if req.deposit_amount_minor is not None and is_lead:
        collab.deposit_amount_minor = req.deposit_amount_minor
    if req.responsibilities is not None:
        collab.responsibilities_json = json.dumps([r.model_dump() for r in req.responsibilities])
        done_n = sum(1 for r in req.responsibilities if r.done)
        changes.append(f"Responsibilities updated ({done_n}/{len(req.responsibilities)} completed)")

    # Recompute payment status if fee changed
    if req.agreed_fee_minor is not None:
        pays = list(
            await session.scalars(
                select(CollaborationPaymentModel).where(
                    CollaborationPaymentModel.collaboration_id == collab.id
                )
            )
        )
        _, _, _, _, p_status = _recompute_payment_status(collab, pays)
        collab.payment_status = p_status

    collab.updated_at = now
    if changes:
        await _log_activity(
            session,
            collaboration_id=collab.id,
            actor=actor,
            kind="workspace_updated",
            summary=" • ".join(changes),
        )
    await session.commit()
    return await get_collaboration_workspace(collab_id, actor, session, storage)


@router.post("/{collab_id}/messages", response_model=CollaborationMessageDto, status_code=status.HTTP_201_CREATED)
async def send_collaboration_message(
    collab_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
    body: str = Form(default=""),
    file: UploadFile | None = File(default=None),
) -> CollaborationMessageDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    clean_body = (body or "").strip()
    if not clean_body and file is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a message or attach a file.",
        )

    att_key: str | None = None
    att_name: str | None = None
    if file is not None and file.filename:
        if storage is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="File storage is not configured.",
            )
        raw = await file.read()
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Chat attachment exceeds 50 MB limit.",
            )
        ext = os.path.splitext(file.filename)[1].lower() or ".bin"
        att_key = f"collaborations/{collab.id}/chat/{uuid4().hex}{ext}"
        att_name = file.filename
        await storage.write(
            key=att_key,
            data=raw,
            content_type=file.content_type or "application/octet-stream",
        )

    now = datetime.now(timezone.utc)
    is_lead = collab.lead_creator_id == uid
    msg = CollaborationMessageModel(
        id=str(uuid4()),
        collaboration_id=collab.id,
        sender_id=uid,
        sender_name=actor.full_name,
        body=clean_body,
        attachment_storage_key=att_key,
        attachment_filename=att_name,
        read_by_lead=is_lead,
        read_by_collaborator=not is_lead,
        created_at=now,
    )
    session.add(msg)
    collab.updated_at = now
    await session.commit()

    creators_map = await _load_creator_summaries(session, storage, {uid})
    sender_info = creators_map.get(uid)
    att_url = await _presign_optional(storage, att_key)

    return CollaborationMessageDto(
        id=msg.id,
        collaboration_id=msg.collaboration_id,
        sender_id=msg.sender_id,
        sender_name=msg.sender_name,
        sender_avatar_url=sender_info.avatar_url if sender_info else None,
        sender_initials=sender_info.initials if sender_info else _initials(actor.full_name),
        is_me=True,
        body=msg.body,
        attachment_url=att_url,
        attachment_filename=msg.attachment_filename,
        read_by_lead=msg.read_by_lead,
        read_by_collaborator=msg.read_by_collaborator,
        created_at=msg.created_at,
    )


@router.post("/{collab_id}/messages/read")
async def mark_collaboration_messages_read(
    collab_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, int]:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)
    is_lead = collab.lead_creator_id == uid

    msgs = list(
        await session.scalars(
            select(CollaborationMessageModel).where(
                CollaborationMessageModel.collaboration_id == collab.id
            )
        )
    )
    updated = 0
    for m in msgs:
        if is_lead and not m.read_by_lead:
            m.read_by_lead = True
            updated += 1
        elif not is_lead and not m.read_by_collaborator:
            m.read_by_collaborator = True
            updated += 1
    if updated:
        await session.commit()
    return {"marked_read": updated}


@router.post("/{collab_id}/files", response_model=CollaborationFileDto, status_code=status.HTTP_201_CREATED)
async def upload_collaboration_file(
    collab_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
    file: UploadFile = File(...),
    assigned_category: str = Form(default="Deliverables"),
) -> CollaborationFileDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    if storage is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage Vault is not configured.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 150 MB upload limit.",
        )

    filename = (file.filename or "upload.bin").strip()
    content_type = (file.content_type or "application/octet-stream").strip()

    # Ensure browser-playable H.264 MP4 for video uploads (same standard as Gallery & Community)
    if is_video_filename(filename) and not filename.lower().endswith(".webm") and ffmpeg_available():
        try:
            mp4_bytes = await transcode_bytes_to_web_mp4(
                raw, source_filename=filename, timeout_seconds=90
            )
            if mp4_bytes:
                raw = mp4_bytes
                base_name, _ = os.path.splitext(filename)
                filename = f"{base_name}.mp4"
                content_type = "video/mp4"
        except Exception:
            logger.warning("Video transcode skipped for collaboration file %s", filename)

    content_hash = hashlib.sha256(raw).hexdigest()
    storage_key = f"assets/{content_hash[:2]}/{content_hash[2:4]}/{content_hash}"

    # Write directly to existing Storage Vault bucket
    if await storage.exists(key=storage_key) is None:
        await storage.write(key=storage_key, data=raw, content_type=content_type)

    now = datetime.now(timezone.utc)
    stored_obj = await session.get(StoredObjectModel, content_hash)
    if stored_obj is None:
        session.add(
            StoredObjectModel(
                content_hash=content_hash,
                byte_size=len(raw),
                content_type=content_type[:128],
                reference_count=1,
                created_at=now,
            )
        )
    else:
        stored_obj.reference_count = int(stored_obj.reference_count or 0) + 1

    file_id = str(uuid4())
    is_lead = collab.lead_creator_id == uid
    # Lead creator uploads are pre-approved; collaborator uploads enter pending_review for lead approval
    initial_approval = "approved" if is_lead else "pending_review"

    c_file = CollaborationFileModel(
        id=file_id,
        collaboration_id=collab.id,
        project_id=collab.project_id,
        uploader_id=uid,
        uploader_name=actor.full_name,
        uploader_role="lead" if is_lead else "collaborator",
        filename=filename[:260],
        content_type=content_type[:120],
        byte_size=len(raw),
        storage_key=storage_key,
        content_hash=content_hash,
        assigned_category=(assigned_category or "Deliverables").strip()[:120],
        approval_status=initial_approval,
        reviewed_by_id=uid if is_lead else None,
        reviewed_at=now if is_lead else None,
        released_to_client=False,
        created_at=now,
    )
    session.add(c_file)
    session.add(
        StorageEventModel(
            id=str(uuid4()),
            account_id=uid,
            asset_id=file_id,
            kind="upload",
            byte_size=len(raw),
            occurred_at=now,
        )
    )

    # Auto-advance workspace status on first file upload
    if collab.status == "accepted":
        collab.status = "in_progress"
    elif not is_lead and collab.status == "in_progress":
        collab.status = "awaiting_review"

    # Set cover image if none set yet and uploaded file is an image
    if not collab.cover_storage_key and content_type.startswith("image/"):
        collab.cover_storage_key = storage_key

    collab.updated_at = now
    await _log_activity(
        session,
        collaboration_id=collab.id,
        actor=actor,
        kind="file_uploaded",
        summary=f"Uploaded {filename} ({c_file.assigned_category}) to Storage Vault"
        + (" — awaiting lead creator review." if not is_lead else "."),
    )
    await session.commit()

    view_url = await _presign_optional(storage, storage_key, content_type=content_type)
    dl_url = await _presign_optional(storage, storage_key, as_filename=filename)

    return CollaborationFileDto(
        id=c_file.id,
        collaboration_id=c_file.collaboration_id,
        project_id=c_file.project_id,
        uploader_id=c_file.uploader_id,
        uploader_name=c_file.uploader_name,
        uploader_role=c_file.uploader_role,
        filename=c_file.filename,
        content_type=c_file.content_type,
        byte_size=c_file.byte_size,
        assigned_category=c_file.assigned_category,
        url=view_url,
        download_url=dl_url,
        approval_status=c_file.approval_status,
        review_note=c_file.review_note or "",
        reviewed_by_id=c_file.reviewed_by_id,
        reviewed_at=c_file.reviewed_at,
        released_to_client=c_file.released_to_client,
        released_asset_id=c_file.released_asset_id,
        released_at=c_file.released_at,
        created_at=c_file.created_at,
    )


@router.patch("/{collab_id}/files/{file_id}/review", response_model=CollaborationFileDto)
async def review_collaboration_file(
    collab_id: str,
    file_id: str,
    req: CollaborationFileReviewRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationFileDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    if actor.role is not UserRole.ADMIN and collab.lead_creator_id != uid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the lead creator can approve files or request revisions.",
        )

    c_file = await session.get(CollaborationFileModel, file_id)
    if c_file is None or c_file.collaboration_id != collab.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Collaboration file not found.",
        )

    now = datetime.now(timezone.utc)
    if req.action == "approve":
        c_file.approval_status = "approved"
        c_file.review_note = req.note.strip()
        summary = f"Approved file {c_file.filename} for client delivery."
    else:
        c_file.approval_status = "revision_requested"
        c_file.review_note = req.note.strip() or "Revision requested by lead creator."
        c_file.released_to_client = False
        summary = f"Requested revision on {c_file.filename}: {c_file.review_note}"

    c_file.reviewed_by_id = uid
    c_file.reviewed_at = now
    collab.updated_at = now

    await _log_activity(
        session,
        collaboration_id=collab.id,
        actor=actor,
        kind="file_reviewed",
        summary=summary,
    )
    await session.commit()

    view_url = await _presign_optional(storage, c_file.storage_key, content_type=c_file.content_type)
    dl_url = await _presign_optional(storage, c_file.storage_key, as_filename=c_file.filename)

    return CollaborationFileDto(
        id=c_file.id,
        collaboration_id=c_file.collaboration_id,
        project_id=c_file.project_id,
        uploader_id=c_file.uploader_id,
        uploader_name=c_file.uploader_name,
        uploader_role=c_file.uploader_role,
        filename=c_file.filename,
        content_type=c_file.content_type,
        byte_size=int(c_file.byte_size or 0),
        assigned_category=c_file.assigned_category or "Deliverables",
        url=view_url,
        download_url=dl_url,
        approval_status=c_file.approval_status,
        review_note=c_file.review_note or "",
        reviewed_by_id=c_file.reviewed_by_id,
        reviewed_at=c_file.reviewed_at,
        released_to_client=bool(c_file.released_to_client),
        released_asset_id=c_file.released_asset_id,
        released_at=c_file.released_at,
        created_at=c_file.created_at,
    )


@router.post("/{collab_id}/files/{file_id}/release", response_model=CollaborationFileDto)
async def release_collaboration_file_to_client(
    collab_id: str,
    file_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep,
) -> CollaborationFileDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    if actor.role is not UserRole.ADMIN and collab.lead_creator_id != uid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the lead creator can release approved files to the client.",
        )

    c_file = await session.get(CollaborationFileModel, file_id)
    if c_file is None or c_file.collaboration_id != collab.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Collaboration file not found.",
        )

    if c_file.approval_status != "approved":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only approved files can be released to the client. Approve this file first.",
        )

    now = datetime.now(timezone.utc)
    if not c_file.released_to_client:
        c_file.released_to_client = True
        c_file.released_at = now

        # If linked to a shared studio project, publish directly to the client gallery
        # reusing the exact same Storage Vault content_hash without duplicating bytes!
        if collab.project_id and not c_file.released_asset_id and c_file.content_hash:
            asset_id = str(uuid4())
            session.add(
                AssetModel(
                    id=asset_id,
                    project_id=collab.project_id,
                    content_hash=c_file.content_hash,
                    kind="original",
                    filename=c_file.filename[:255],
                    uploaded_by=c_file.uploader_id,
                    released_at=now,
                    created_at=now,
                )
            )
            stored_obj = await session.get(StoredObjectModel, c_file.content_hash)
            if stored_obj:
                stored_obj.reference_count = int(stored_obj.reference_count or 0) + 1
            c_file.released_asset_id = asset_id

        collab.updated_at = now
        await _log_activity(
            session,
            collaboration_id=collab.id,
            actor=actor,
            kind="file_released",
            summary=f"Released approved file {c_file.filename} to the client gallery.",
        )
        await session.commit()

    view_url = await _presign_optional(storage, c_file.storage_key, content_type=c_file.content_type)
    dl_url = await _presign_optional(storage, c_file.storage_key, as_filename=c_file.filename)

    return CollaborationFileDto(
        id=c_file.id,
        collaboration_id=c_file.collaboration_id,
        project_id=c_file.project_id,
        uploader_id=c_file.uploader_id,
        uploader_name=c_file.uploader_name,
        uploader_role=c_file.uploader_role,
        filename=c_file.filename,
        content_type=c_file.content_type,
        byte_size=int(c_file.byte_size or 0),
        assigned_category=c_file.assigned_category or "Deliverables",
        url=view_url,
        download_url=dl_url,
        approval_status=c_file.approval_status,
        review_note=c_file.review_note or "",
        reviewed_by_id=c_file.reviewed_by_id,
        reviewed_at=c_file.reviewed_at,
        released_to_client=bool(c_file.released_to_client),
        released_asset_id=c_file.released_asset_id,
        released_at=c_file.released_at,
        created_at=c_file.created_at,
    )


@router.post("/{collab_id}/payments", response_model=CollaborationPaymentDto, status_code=status.HTTP_201_CREATED)
async def record_collaboration_payment(
    collab_id: str,
    req: CollaborationPaymentCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CollaborationPaymentDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)
    now = datetime.now(timezone.utc)

    payee_user = await session.get(UserModel, collab.collaborator_id)
    payer_user = await session.get(UserModel, collab.lead_creator_id)
    payee_name = (
        f"{payee_user.first_name} {payee_user.last_name}".strip()
        if payee_user
        else "Collaborator"
    )
    payer_name = (
        f"{payer_user.first_name} {payer_user.last_name}".strip()
        if payer_user
        else "Lead Creator"
    )

    is_payee = uid == collab.collaborator_id
    pay_id = str(uuid4())
    exp_id = str(uuid4())
    kind_label = req.kind.replace("_", " ").title()

    # Sync lead creator's payout directly into Billing & Reports (`creator_expenses`)
    session.add(
        CreatorExpenseModel(
            id=exp_id,
            creator_id=collab.lead_creator_id,
            project_id=collab.project_id,
            category="Collaborator Payout",
            description=f"{kind_label} to {payee_name} — {collab.title}"[:300],
            amount_minor=req.amount_minor,
            currency=collab.currency or "GBP",
            expense_date=now,
            created_at=now,
        )
    )

    payment = CollaborationPaymentModel(
        id=pay_id,
        collaboration_id=collab.id,
        payer_id=collab.lead_creator_id,
        payee_id=collab.collaborator_id,
        kind=req.kind,
        amount_minor=req.amount_minor,
        currency=collab.currency or "GBP",
        method=req.method,
        status="confirmed" if is_payee else "recorded",
        reference=req.reference.strip() or f"COL-{pay_id[:8].upper()}",
        note=req.note.strip(),
        recorded_by_id=uid,
        accepted_by_id=uid if is_payee else None,
        expense_id=exp_id,
        paid_at=now,
        created_at=now,
    )
    session.add(payment)
    await session.flush()

    all_pays = list(
        await session.scalars(
            select(CollaborationPaymentModel).where(
                CollaborationPaymentModel.collaboration_id == collab.id
            )
        )
    )
    _, _, _, _, p_status = _recompute_payment_status(collab, all_pays)
    collab.payment_status = p_status
    collab.updated_at = now

    await _log_activity(
        session,
        collaboration_id=collab.id,
        actor=actor,
        kind="payment_recorded",
        summary=f"Recorded {kind_label} payment of {_fmt_money(req.amount_minor, collab.currency)} via {req.method.replace('_', ' ').title()} (Status: {p_status.replace('_', ' ').title()}).",
    )
    await session.commit()

    return CollaborationPaymentDto(
        id=payment.id,
        collaboration_id=payment.collaboration_id,
        collaboration_title=collab.title,
        payer_id=payment.payer_id,
        payer_name=payer_name,
        payee_id=payment.payee_id,
        payee_name=payee_name,
        direction="income" if payment.payee_id == uid else "expense",
        kind=payment.kind,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
        method=payment.method,
        status=payment.status,
        reference=payment.reference,
        note=payment.note,
        recorded_by_id=payment.recorded_by_id,
        accepted_by_id=payment.accepted_by_id,
        expense_id=payment.expense_id,
        paid_at=payment.paid_at,
        created_at=payment.created_at,
    )


@router.post("/{collab_id}/payments/{payment_id}/accept", response_model=CollaborationPaymentDto)
async def accept_collaboration_payment(
    collab_id: str,
    payment_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CollaborationPaymentDto:
    _require_creator(actor)
    uid = str(actor.id)
    collab = await _get_collab_for_actor(session, collab_id, actor)

    payment = await session.get(CollaborationPaymentModel, payment_id)
    if payment is None or payment.collaboration_id != collab.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Collaboration payment not found.",
        )

    if actor.role is not UserRole.ADMIN and payment.payee_id != uid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the collaborator receiving payment can confirm receipt.",
        )

    payment.status = "confirmed"
    payment.accepted_by_id = uid
    collab.updated_at = datetime.now(timezone.utc)

    await _log_activity(
        session,
        collaboration_id=collab.id,
        actor=actor,
        kind="payment_accepted",
        summary=f"{actor.full_name} accepted & confirmed receipt of {_fmt_money(payment.amount_minor, payment.currency)} ({payment.kind.title()}).",
    )
    await session.commit()

    payee_user = await session.get(UserModel, payment.payee_id)
    payer_user = await session.get(UserModel, payment.payer_id)
    return CollaborationPaymentDto(
        id=payment.id,
        collaboration_id=payment.collaboration_id,
        collaboration_title=collab.title,
        payer_id=payment.payer_id,
        payer_name=(
            f"{payer_user.first_name} {payer_user.last_name}".strip()
            if payer_user
            else "Lead Creator"
        ),
        payee_id=payment.payee_id,
        payee_name=(
            f"{payee_user.first_name} {payee_user.last_name}".strip()
            if payee_user
            else "Collaborator"
        ),
        direction="income" if payment.payee_id == uid else "expense",
        kind=payment.kind,
        amount_minor=int(payment.amount_minor or 0),
        currency=payment.currency or "GBP",
        method=payment.method or "bank_transfer",
        status=payment.status,
        reference=payment.reference or "",
        note=payment.note or "",
        recorded_by_id=payment.recorded_by_id,
        accepted_by_id=payment.accepted_by_id,
        expense_id=payment.expense_id,
        paid_at=payment.paid_at,
        created_at=payment.created_at,
    )
