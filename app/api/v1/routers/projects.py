"""Project endpoints.

Two audiences, two routers, one set of use cases:

* `/admin/projects` — creating, editing, moving stages, and the settings pages.
  Guarded by `CurrentAdminDep`.
* `/projects` — what a customer sees of their own work. Guarded by
  `CurrentActiveUserDep` plus a row-level check inside the use case, because a
  role says what kind of user you are and not which rows are yours.
"""

from typing import Annotated
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.infrastructure.database import get_session
from app.infrastructure.models.enquiry import EnquiryModel
from app.infrastructure.models.project import ProjectMemberModel, ProjectModel

from app.api.deps import (
    CurrentActiveUserDep,
    CurrentAdminDep,
    CurrentStaffDep,
    CurrentTeamDep,
    get_approve_project,
    get_change_project_stage,
    get_create_project,
    get_get_project,
    get_list_projects,
    get_provision_account,
    get_rate_project,
    get_set_project_members,
    get_summarise_projects,
    get_update_project,
    PaginationDep,
    ProjectRepoDep,
    UserRepoDep,
)
from app.domain.entities.user import UserRole
from pydantic import BaseModel, EmailStr, Field
from app.api.schemas.page import Page
from app.api.schemas.project import (
    ProjectMembersRequest,
    RatingRequest,
    RatingResponse,
    ProjectCreateRequest,
    ProjectDetailResponse,
    ProjectEventResponse,
    ProjectResponse,
    ProjectStageRequest,
    ProjectSummaryResponse,
    ProjectUpdateRequest,
)
from app.application.use_cases.invites.provision_account import ProvisionAccount
from app.application.use_cases.projects.change_project_stage import ChangeProjectStage
from app.application.use_cases.projects.create_project import CreateProject
from app.application.use_cases.projects.approve_project import ApproveProject
from app.application.use_cases.projects.get_project import GetProject
from app.application.use_cases.projects.rate_project import RateProject
from app.application.use_cases.projects.set_project_members import SetProjectMembers
from app.application.use_cases.projects.list_projects import ListProjects
from app.application.use_cases.projects.summarise_projects import (
    ProjectSummary,
    SummariseProjects,
)
from app.application.use_cases.projects.update_project import UpdateProject
from app.domain.entities.project import Project, ProjectStage
from app.domain.entities.user import User

admin_router = APIRouter(prefix="/admin/projects", tags=["admin: projects"])
creator_router = APIRouter(prefix="/creators/me/projects", tags=["creator: projects"])
router = APIRouter(prefix="/projects", tags=["projects"])


class CustomerOptionResponse(BaseModel):
    id: UUID
    full_name: str
    email: str


class CreatorCustomerCreateRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=50)


class ProjectClientInviteRequest(BaseModel):
    email: EmailStr | None = None
    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)


class ProjectClientInviteResponse(BaseModel):
    customer_id: UUID
    full_name: str
    email: str
    invite_url: str
    link_kind: str  # "invite" | "portal"
    already_existed: bool = False


class CreatorCustomerCreateResponse(BaseModel):
    id: UUID
    full_name: str
    email: str
    invite_url: str | None = None
    already_existed: bool = False


#: Fields the entity does not carry — computed or looked up at response time.
_DERIVED = {"progress", "allowed_next_stages", "customer_name", "creator_name", "summary"}


def _to_response(
    project: Project,
    names: dict[UUID, User],
    summary: ProjectSummary | None = None,
) -> ProjectResponse:
    customer = names.get(project.customer_id) if project.customer_id else None
    creator = names.get(project.creator_id) if project.creator_id else None
    return ProjectResponse(
        **{
            field: getattr(project, field)
            for field in ProjectResponse.model_fields
            if field not in _DERIVED
        },
        progress=project.progress,
        allowed_next_stages=project.allowed_next_stages,
        # A deleted or missing user should not 500 a list of projects.
        # None when unassigned; "Unknown" only when the row vanished, which
        # should not 500 a list of projects.
        customer_name=(customer.full_name if customer else None)
        if project.customer_id is None or customer
        else "Unknown",
        creator_name=creator.full_name if creator else None,
        summary=ProjectSummaryResponse(
            photos=summary.photos,
            released=summary.released,
            open_comments=summary.open_comments,
            billed_minor=summary.billed_minor,
            paid_minor=summary.paid_minor,
            outstanding_minor=summary.outstanding_minor,
        )
        if summary
        else None,
    )


def _detail(
    project: Project,
    names: dict[UUID, User],
    events: list,
    summary: ProjectSummary | None = None,
) -> ProjectDetailResponse:
    """The project, its timeline, and how to reach the client.

    The contact details are read from the customer's account rather than
    stored on the project, so a client who changes their number changes it
    once.
    """
    customer = names.get(project.customer_id) if project.customer_id else None
    return ProjectDetailResponse(
        **_to_response(project, names, summary).model_dump(),
        events=[ProjectEventResponse.model_validate(e, from_attributes=True) for e in events],
        customer_email=customer.email if customer else None,
        customer_phone=customer.phone if customer else None,
        customer_whatsapp=customer.whatsapp if customer else None,
    )


async def _names_for(users: UserRepoDep, *projects: Project) -> dict[UUID, User]:
    """One lookup covering every customer and creator on the page."""
    ids = {p.customer_id for p in projects if p.customer_id} | {
        p.creator_id for p in projects if p.creator_id
    }
    return await users.get_many(ids)


# --- Admin ----------------------------------------------------------------


@admin_router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    admin: CurrentAdminDep,  # creating work is a business act, not a shoot task
    use_case: Annotated[CreateProject, Depends(get_create_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    project = await use_case.execute(actor_id=admin.id, **body.model_dump())
    return _to_response(project, await _names_for(users, project))


@admin_router.get("", response_model=Page[ProjectResponse])
async def list_projects(
    actor: CurrentTeamDep,
    page: PaginationDep,
    use_case: Annotated[ListProjects, Depends(get_list_projects)],
    summarise: Annotated[SummariseProjects, Depends(get_summarise_projects)],
    stage: ProjectStage | None = Query(default=None),
    customer_id: UUID | None = Query(default=None),
    creator_id: UUID | None = Query(default=None),
    #: "What can this person open?" — the inverse of a project's team list.
    #: Ignored for a coordinator, who is always scoped to their own.
    access_for: UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    #: Inclusive both ends — the 14th to the 16th means those three days.
    event_from: date | None = Query(default=None),
    event_to: date | None = Query(default=None),
    #: Deadline on or before today plus this many days. Includes work that is
    #: already late, and excludes delivered and closed projects — a "due soon"
    #: list padded with finished jobs stops being read.
    due_within_days: int | None = Query(default=None, ge=0, le=365),
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> Page[ProjectResponse]:
    result = await use_case.execute(
        actor,
        limit=page.limit, offset=page.offset, stage=stage,
        customer_id=customer_id, creator_id=creator_id, search=q,
        event_from=event_from, event_to=event_to,
        due_within_days=due_within_days,
        access_for=access_for,
    )
    names = await _names_for(users, *result.items)
    # Three queries for the page, not three per card.
    summaries = await summarise.execute([p.id for p in result.items])
    return Page[ProjectResponse](
        items=[_to_response(p, names, summaries.get(p.id)) for p in result.items],
        total=result.total,
        limit=result.limit,
        offset=result.offset,
    )


@admin_router.get("/event-types", response_model=list[str])
async def event_types(
    _team: CurrentTeamDep,
    projects: ProjectRepoDep,
) -> list[str]:
    """Categories already in use, for the picker on a project.

    **Declared above `/{project_id}`.** FastAPI matches in definition order,
    so below it the literal path is read as a project id and the request 422s
    on a malformed UUID — the same trap `/triage` has on enquiries.
    """
    return await projects.event_types()


@admin_router.put("/{project_id}/members", response_model=ProjectResponse)
async def set_members(
    project_id: UUID,
    body: ProjectMembersRequest,
    # Admin, deliberately: a coordinator who could add themselves to a
    # project could reach every client in the system.
    admin: CurrentAdminDep,
    use_case: Annotated[SetProjectMembers, Depends(get_set_project_members)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    """Put Cabmora people on a shoot."""
    project = await use_case.execute(project_id=project_id, user_ids=body.user_ids)
    return _to_response(project, await _names_for(users, project))


@admin_router.get("/{project_id}", response_model=ProjectDetailResponse)
async def get_project_admin(
    project_id: UUID,
    actor: CurrentTeamDep,
    use_case: Annotated[GetProject, Depends(get_get_project)],
    summarise: Annotated[SummariseProjects, Depends(get_summarise_projects)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectDetailResponse:
    """Summarised like the list, because the settings page now has to read the
    money: since the watermark lifts on payment rather than on approval, the
    screen cannot say what a client will see without knowing whether the job
    has been paid for."""
    project, events = await use_case.execute(project_id, actor)
    names = await _names_for(users, project)
    summaries = await summarise.execute([project.id])
    return _detail(project, names, events, summaries.get(project.id))


@admin_router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: UUID,
    body: ProjectUpdateRequest,
    actor: CurrentTeamDep,
    use_case: Annotated[UpdateProject, Depends(get_update_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    """Details and the four delivery settings — the project settings page."""
    changes = body.model_dump(exclude_unset=True)
    project = await use_case.execute(project_id, actor, changes)
    return _to_response(project, await _names_for(users, project))


@admin_router.post("/{project_id}/stage", response_model=ProjectResponse)
async def change_stage(
    project_id: UUID,
    body: ProjectStageRequest,
    actor: CurrentTeamDep,
    use_case: Annotated[ChangeProjectStage, Depends(get_change_project_stage)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    """Separate from PATCH so the transition rules always run."""
    project = await use_case.execute(project_id, actor, body.stage)
    return _to_response(project, await _names_for(users, project))


# --- Customer -------------------------------------------------------------


@router.get("", response_model=Page[ProjectResponse])
async def list_my_projects(
    user: CurrentActiveUserDep,
    page: PaginationDep,
    use_case: Annotated[ListProjects, Depends(get_list_projects)],
    summarise: Annotated[SummariseProjects, Depends(get_summarise_projects)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> Page[ProjectResponse]:
    """Only the caller's own projects.

    `customer_id` is taken from the session, never from a query parameter —
    accepting it from the client would make every customer's work readable by
    changing a number in the URL.

    Summarised like the admin list, because the counts answer the client's
    questions too: are there photographs I can look at, is anything waiting
    on me, do I owe anything. Every figure in the summary is already theirs —
    their gallery, their change requests, their invoice — so it tells them
    nothing they could not get by opening the project.
    """
    result = await use_case.execute(
        user, limit=page.limit, offset=page.offset, customer_id=user.id
    )
    # No stage filter. A draft used to be stripped out here, which meant
    # `total` counted rows that were never returned — the client was told they
    # had a project and shown nothing — and a page could come back shorter
    # than the page size. Ownership is the whole rule now, and the query above
    # applies it, so `items` and `total` describe the same set.
    names = await _names_for(users, *result.items)
    summaries = await summarise.execute([p.id for p in result.items])
    return Page[ProjectResponse](
        items=[_to_response(p, names, summaries.get(p.id)) for p in result.items],
        total=result.total,
        limit=result.limit,
        offset=result.offset,
    )


@router.get("/{project_id}", response_model=ProjectDetailResponse)
async def get_my_project(
    project_id: UUID,
    user: CurrentActiveUserDep,
    use_case: Annotated[GetProject, Depends(get_get_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectDetailResponse:
    project, events = await use_case.execute(project_id, user)
    return ProjectDetailResponse(
        **_to_response(project, await _names_for(users, project)).model_dump(),
        events=[ProjectEventResponse.model_validate(e, from_attributes=True) for e in events],
    )


def _rating(rating) -> RatingResponse:
    place = get_settings().google_place_id
    return RatingResponse(
        stars=rating.stars,
        words=rating.words,
        may_publish=rating.may_publish,
        created_at=rating.created_at,
        updated_at=rating.updated_at,
        # Google's own review form, with our listing already chosen. There is
        # no API that posts a review for somebody, and pretending otherwise
        # would mean either inventing reviews or silently dropping them.
        google_review_url=(
            f"https://search.google.com/local/writereview?placeid={place}"
            if place
            else None
        ),
    )


@router.put("/{project_id}/rating", response_model=RatingResponse)
async def rate_my_project(
    project_id: UUID,
    body: RatingRequest,
    user: CurrentActiveUserDep,
    use_case: Annotated[RateProject, Depends(get_rate_project)],
) -> RatingResponse:
    """Score the finished work.

    PUT rather than POST: there is one rating per project and sending it twice
    means the client changed their mind, not that they left two.
    """
    rating = await use_case.execute(
        project_id=project_id,
        actor=user,
        stars=body.stars,
        words=body.words,
        may_publish=body.may_publish,
    )
    return _rating(rating)


@router.get("/{project_id}/rating", response_model=RatingResponse | None)
async def get_my_project_rating(
    project_id: UUID,
    user: CurrentActiveUserDep,
    use_case: Annotated[RateProject, Depends(get_rate_project)],
) -> RatingResponse | None:
    """What they said last time, so the stars open where they left them."""
    rating = await use_case.current(project_id=project_id, actor=user)
    return _rating(rating) if rating else None


@router.post("/{project_id}/approve", response_model=ProjectResponse)
async def approve_project(
    project_id: UUID,
    user: CurrentActiveUserDep,
    use_case: Annotated[ApproveProject, Depends(get_approve_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    """The client accepts the work.

    Deliberately not a PATCH of `stage`: approval is one move with one actor
    and a record attached, and routing it through the general stage endpoint
    would need that endpoint to stop being manager-only.
    """
    project = await use_case.execute(project_id, user)
    return _to_response(project, await _names_for(users, project))


# --- Creator --------------------------------------------------------------


@creator_router.get("/customers", response_model=list[CustomerOptionResponse])
async def creator_list_customers(
    actor: CurrentStaffDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    q: str | None = Query(default=None, max_length=255),
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> list[CustomerOptionResponse]:
    """Registered customer accounts this creator has worked with, plus exact-email lookup."""
    query_clean = (q or "").strip().lower()
    if actor.role is UserRole.CREATOR:
        uid = str(actor.id)
        member_project_ids = list(
            await session.scalars(
                select(ProjectMemberModel.project_id).where(ProjectMemberModel.user_id == uid)
            )
        )
        proj_conds = [ProjectModel.creator_id == uid]
        if member_project_ids:
            proj_conds.append(ProjectModel.id.in_(member_project_ids))
        proj_customer_ids = set(
            await session.scalars(
                select(ProjectModel.customer_id).where(
                    or_(*proj_conds), ProjectModel.customer_id.is_not(None)
                )
            )
        )
        enq_customer_ids = set(
            await session.scalars(
                select(EnquiryModel.customer_id).where(
                    EnquiryModel.assigned_to == uid, EnquiryModel.customer_id.is_not(None)
                )
            )
        )
        allowed_ids = {UUID(cid) for cid in (proj_customer_ids | enq_customer_ids) if cid}
        matched_users: dict[UUID, User] = (
            await users.get_many(allowed_ids) if allowed_ids else {}
        )
        results: list[CustomerOptionResponse] = []
        seen: set[UUID] = set()
        for u in matched_users.values():
            if u.role is not UserRole.CUSTOMER:
                continue
            if query_clean and (
                query_clean not in u.full_name.lower()
                and query_clean not in u.email.lower()
            ):
                continue
            seen.add(u.id)
            results.append(CustomerOptionResponse(id=u.id, full_name=u.full_name, email=u.email))

        # Allow exact-email lookup so a creator can attach a client who already registered
        # on Cabmora without exposing any other creator's client directory.
        if query_clean and "@" in query_clean:
            exact = await users.get_by_email(query_clean)
            if exact is not None and exact.role is UserRole.CUSTOMER and exact.id not in seen:
                results.insert(
                    0,
                    CustomerOptionResponse(
                        id=exact.id, full_name=exact.full_name, email=exact.email
                    ),
                )
        return results

    customers = await users.list_all(
        limit=100, offset=0, role=UserRole.CUSTOMER, search=query_clean or None
    )
    return [
        CustomerOptionResponse(id=u.id, full_name=u.full_name, email=u.email)
        for u in customers
    ]


@creator_router.post(
    "/customers",
    response_model=CreatorCustomerCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def creator_create_customer(
    body: CreatorCustomerCreateRequest,
    actor: CurrentStaffDep,
    provision: Annotated[ProvisionAccount, Depends(get_provision_account)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> CreatorCustomerCreateResponse:
    """Create and invite a client account directly from a creator's New Project modal.

    If a customer account already exists for that email, returns it cleanly so the
    creator can link them to the new project immediately without a duplicate-email error.
    """
    clean_email = str(body.email).strip().lower()
    existing = await users.get_by_email(clean_email)
    if existing is not None:
        if existing.role is not UserRole.CUSTOMER:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That email belongs to a creator or staff account, not a client account.",
            )
        return CreatorCustomerCreateResponse(
            id=existing.id,
            full_name=existing.full_name,
            email=existing.email,
            invite_url=None,
            already_existed=True,
        )

    provisioned = await provision.execute(
        email=clean_email,
        first_name=body.first_name.strip(),
        last_name=body.last_name.strip(),
        role=UserRole.CUSTOMER,
        phone=(body.phone or "").strip() or None,
        reply_to=actor.email,
    )
    return CreatorCustomerCreateResponse(
        id=provisioned.user.id,
        full_name=provisioned.user.full_name,
        email=provisioned.user.email,
        invite_url=provisioned.invite_url,
        already_existed=False,
    )


@creator_router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def creator_create_project(
    body: ProjectCreateRequest,
    actor: CurrentStaffDep,
    use_case: Annotated[CreateProject, Depends(get_create_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    payload = body.model_dump()
    if actor.role is UserRole.CREATOR:
        payload["creator_id"] = actor.id
    project = await use_case.execute(actor_id=actor.id, **payload)
    return _to_response(project, await _names_for(users, project))


@creator_router.get("", response_model=Page[ProjectResponse])
async def creator_list_projects(
    actor: CurrentStaffDep,
    page: PaginationDep,
    use_case: Annotated[ListProjects, Depends(get_list_projects)],
    summarise: Annotated[SummariseProjects, Depends(get_summarise_projects)],
    stage: ProjectStage | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> Page[ProjectResponse]:
    result = await use_case.execute(
        actor,
        limit=page.limit,
        offset=page.offset,
        stage=stage,
        search=q,
    )
    names = await _names_for(users, *result.items)
    summaries = await summarise.execute([p.id for p in result.items])
    return Page[ProjectResponse](
        items=[_to_response(p, names, summaries.get(p.id)) for p in result.items],
        total=result.total,
        limit=result.limit,
        offset=result.offset,
    )


@creator_router.get("/{project_id}", response_model=ProjectDetailResponse)
async def creator_get_project(
    project_id: UUID,
    actor: CurrentStaffDep,
    use_case: Annotated[GetProject, Depends(get_get_project)],
    summarise: Annotated[SummariseProjects, Depends(get_summarise_projects)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectDetailResponse:
    project, events = await use_case.execute(project_id, actor)
    names = await _names_for(users, project)
    summaries = await summarise.execute([project.id])
    return _detail(project, names, events, summaries.get(project.id))


@creator_router.patch("/{project_id}", response_model=ProjectResponse)
async def creator_update_project(
    project_id: UUID,
    body: ProjectUpdateRequest,
    actor: CurrentStaffDep,
    use_case: Annotated[UpdateProject, Depends(get_update_project)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    changes = body.model_dump(exclude_unset=True)
    project = await use_case.execute(project_id, actor, changes)
    return _to_response(project, await _names_for(users, project))


@creator_router.post("/{project_id}/stage", response_model=ProjectResponse)
async def creator_change_stage(
    project_id: UUID,
    body: ProjectStageRequest,
    actor: CurrentStaffDep,
    use_case: Annotated[ChangeProjectStage, Depends(get_change_project_stage)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectResponse:
    project = await use_case.execute(project_id, actor, body.stage)
    return _to_response(project, await _names_for(users, project))


@creator_router.post("/{project_id}/client-invite", response_model=ProjectClientInviteResponse)
async def creator_assign_client_and_invite(
    project_id: UUID,
    body: ProjectClientInviteRequest,
    actor: CurrentStaffDep,
    get_project: Annotated[GetProject, Depends(get_get_project)],
    update_project: Annotated[UpdateProject, Depends(get_update_project)],
    provision: Annotated[ProvisionAccount, Depends(get_provision_account)],
    users: UserRepoDep = None,  # type: ignore[assignment]
) -> ProjectClientInviteResponse:
    """Attach a client email to a project (e.g. created with 'Decide later') and return a copyable invite link."""
    project, _events = await get_project.execute(project_id, actor)
    base_url = (get_settings().public_base_url or "").rstrip("/")

    if body.email is not None:
        clean_email = str(body.email).strip().lower()
        existing = await users.get_by_email(clean_email)
        if existing is not None:
            if existing.role is not UserRole.CUSTOMER:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="That email belongs to a creator or staff account, not a client account.",
                )
            if project.customer_id != existing.id:
                await update_project.execute(project_id, actor, {"customer_id": existing.id})
            if existing.hashed_password is None:
                invite_url = await provision.reissue_invite(existing, reply_to=actor.email)
                return ProjectClientInviteResponse(
                    customer_id=existing.id,
                    full_name=existing.full_name,
                    email=existing.email,
                    invite_url=invite_url,
                    link_kind="invite",
                    already_existed=True,
                )
            return ProjectClientInviteResponse(
                customer_id=existing.id,
                full_name=existing.full_name,
                email=existing.email,
                invite_url=f"{base_url}/client/projects/{project_id}" if base_url else f"/client/projects/{project_id}",
                link_kind="portal",
                already_existed=True,
            )

        # Derive friendly fallback names from email prefix when only email is entered
        local_part = clean_email.split("@")[0].replace(".", " ").replace("_", " ").replace("-", " ")
        tokens = [t.capitalize() for t in local_part.split() if t]
        first = (body.first_name or "").strip() or (tokens[0] if tokens else "Client")
        last = (body.last_name or "").strip() or (
            " ".join(tokens[1:]) if len(tokens) > 1 else "Guest"
        )
        provisioned = await provision.execute(
            email=clean_email,
            first_name=first,
            last_name=last,
            role=UserRole.CUSTOMER,
            reply_to=actor.email,
        )
        await update_project.execute(project_id, actor, {"customer_id": provisioned.user.id})
        return ProjectClientInviteResponse(
            customer_id=provisioned.user.id,
            full_name=provisioned.user.full_name,
            email=provisioned.user.email,
            invite_url=provisioned.invite_url,
            link_kind="invite",
            already_existed=False,
        )

    # No email provided: reissue/retrieve link for the currently assigned client
    if project.customer_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a client email address first to generate an invite link.",
        )
    assigned = await users.get_by_id(project.customer_id)
    if assigned is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assigned client account was not found.",
        )
    if assigned.hashed_password is None:
        invite_url = await provision.reissue_invite(assigned, reply_to=actor.email)
        return ProjectClientInviteResponse(
            customer_id=assigned.id,
            full_name=assigned.full_name,
            email=assigned.email,
            invite_url=invite_url,
            link_kind="invite",
            already_existed=True,
        )
    return ProjectClientInviteResponse(
        customer_id=assigned.id,
        full_name=assigned.full_name,
        email=assigned.email,
        invite_url=f"{base_url}/client/projects/{project_id}" if base_url else f"/client/projects/{project_id}",
        link_kind="portal",
        already_existed=True,
    )
