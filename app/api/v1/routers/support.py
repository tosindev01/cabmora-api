"""Reporting something that is broken, and the console inbox that receives it.

Two routers in one file because they are two halves of one feature: anybody
signed in may report, and only an administrator may read the pile. Splitting
them across files would hide that the second exists.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CurrentActiveUserDep,
    CurrentAdminDep,
    get_email_sender,
    get_list_issues,
    get_list_my_issues,
    get_report_issue,
    get_update_issue,
)
from app.core.config import get_settings
from app.domain.entities.user import UserRole
from app.infrastructure.database import get_session
from app.infrastructure.models.user import UserModel
from app.api.schemas.support import (
    AdminIssueResponse,
    IssueCreateRequest,
    IssueResponse,
    IssueUpdateRequest,
)
from app.application.use_cases.support.report_issue import (
    ListIssues,
    ListMyIssues,
    ReportIssue,
    UpdateIssue,
)
from app.domain.entities.issue_report import IssueReport, IssueStatus

router = APIRouter(prefix="/issues", tags=["support"])
admin_router = APIRouter(prefix="/admin/issues", tags=["support"])


def _response(issue: IssueReport) -> IssueResponse:
    return IssueResponse(
        id=issue.id,
        reference_number=issue.reference_number or f"CAB-{issue.created_at.year}-{issue.id.hex[:6].upper()}",
        category=issue.category or "General",
        summary=issue.summary,
        detail=issue.detail,
        page_path=issue.page_path,
        status=issue.status,
        created_at=issue.created_at,
        resolved_at=issue.resolved_at,
        resolution=issue.resolution,
    )


def _status_label(st: IssueStatus) -> str:
    return {
        IssueStatus.OPEN: "Pending",
        IssueStatus.INVESTIGATING: "Under Review",
        IssueStatus.RESOLVED: "Resolved",
        IssueStatus.WONT_FIX: "Closed",
    }.get(st, st.value.replace("_", " ").title())


@router.post("", response_model=IssueResponse, status_code=status.HTTP_201_CREATED)
async def report_issue(
    body: IssueCreateRequest,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ReportIssue, Depends(get_report_issue)],
) -> IssueResponse:
    """Say something is wrong. Open to every signed-in account, by design."""
    issue = await use_case.execute(
        actor=actor,
        summary=body.summary,
        detail=body.detail,
        page_path=body.page_path,
        category=body.category,
    )
    resp = _response(issue)
    try:
        settings = get_settings()
        base_url = settings.public_base_url.rstrip("/")
        portal_path = "/client/issues" if actor.role is UserRole.CUSTOMER else "/issues"
        sender = get_email_sender()
        # 1. Confirm receipt with reference number to the user
        await sender.send_issue_notification(
            to=actor.email,
            recipient_first_name=actor.first_name or "there",
            reference_number=resp.reference_number,
            category=resp.category,
            summary=resp.summary,
            status_label=_status_label(resp.status),
            portal_url=f"{base_url}{portal_path}",
            is_admin_alert=False,
            is_status_update=False,
            detail=resp.detail,
        )
        # 2. Alert Cabmora support inbox
        support_to = (settings.support_email or "").strip()
        if support_to and support_to.lower() != actor.email.lower():
            admin_url = (
                f"{settings.admin_base_url.rstrip('/')}/admin/issues"
                if settings.admin_base_url
                else f"{base_url}/admin/issues"
            )
            await sender.send_issue_notification(
                to=support_to,
                recipient_first_name="Cabmora Support",
                reference_number=resp.reference_number,
                category=resp.category,
                summary=resp.summary,
                status_label=_status_label(resp.status),
                portal_url=admin_url,
                is_admin_alert=True,
                is_status_update=False,
                reporter_name=actor.full_name or actor.email,
                reporter_email=actor.email,
                detail=resp.detail,
            )
    except Exception:
        pass
    return resp


@router.get("", response_model=list[IssueResponse])
async def my_issues(
    actor: CurrentActiveUserDep,
    use_case: Annotated[ListMyIssues, Depends(get_list_my_issues)],
) -> list[IssueResponse]:
    """What the caller has reported. Scoped by the use case, not by a
    parameter — a reporter id in a query string is how one person reads
    another's reports."""
    return [_response(issue) for issue in await use_case.execute(actor=actor)]


@admin_router.get("", response_model=list[AdminIssueResponse])
async def list_issues(
    _: CurrentAdminDep,
    use_case: Annotated[ListIssues, Depends(get_list_issues)],
    issue_status: IssueStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[AdminIssueResponse]:
    """The inbox.

    Administrators only for now. It is not one of the grantable sections, so a
    coordinator cannot be let in without widening the permission union — worth
    doing once there is enough traffic for somebody other than an admin to be
    triaging it.
    """
    return [
        AdminIssueResponse(
            **_response(reported.issue).model_dump(),
            reporter_name=reported.reporter_name,
            reporter_email=reported.reporter_email,
        )
        for reported in await use_case.execute(
            status=issue_status, limit=limit, offset=offset
        )
    ]


@admin_router.patch("/{issue_id}", response_model=IssueResponse)
async def update_issue(
    issue_id: UUID,
    body: IssueUpdateRequest,
    actor: CurrentAdminDep,
    use_case: Annotated[UpdateIssue, Depends(get_update_issue)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> IssueResponse:
    issue = await use_case.execute(
        issue_id=issue_id,
        actor=actor,
        status=body.status,
        resolution=body.resolution,
    )
    resp = _response(issue)
    try:
        reporter = await session.get(UserModel, str(issue.reporter_id))
        if reporter and reporter.email:
            base_url = get_settings().public_base_url.rstrip("/")
            portal_path = (
                "/client/issues"
                if reporter.role == UserRole.CUSTOMER.value
                else "/issues"
            )
            await get_email_sender().send_issue_notification(
                to=reporter.email,
                recipient_first_name=reporter.first_name or "there",
                reference_number=resp.reference_number,
                category=resp.category,
                summary=resp.summary,
                status_label=_status_label(resp.status),
                resolution=resp.resolution,
                portal_url=f"{base_url}{portal_path}",
                is_admin_alert=False,
                is_status_update=True,
            )
    except Exception:
        pass
    return resp
