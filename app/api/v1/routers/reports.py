"""Creator Reports & Studio Expenses router (Weekly, Monthly, Yearly).

Creator-only business intelligence backed strictly by live PostgreSQL data:
- Business & Project Activities (clients booked, worked on, completed, upcoming, due, overall progress)
- Financial Summary (total income, total expenses, net profit, outstanding invoices)
- Day-to-day Activity Timeline (completed & ongoing work + business events)
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentActiveUserDep
from app.domain.entities.user import UserRole
from app.infrastructure.database import get_session
from app.infrastructure.models.collaboration import DirectMessageModel, ProjectTaskModel
from app.infrastructure.models.enquiry import EnquiryModel
from app.infrastructure.models.expense import CreatorExpenseModel
from app.infrastructure.models.invoice import InvoiceLineItemModel, InvoiceModel, PaymentModel
from app.infrastructure.models.project import ProjectModel

router = APIRouter(prefix="/creators/me", tags=["creator-reports"])

STAGE_PROGRESS: dict[str, int] = {
    "draft": 10,
    "booked": 25,
    "shooting": 45,
    "editing": 70,
    "in_review": 88,
    "delivered": 100,
    "closed": 100,
}


class ReportProjectRowDto(BaseModel):
    id: str
    title: str
    client_name: str
    event_type: str
    stage: str
    progress_percent: int
    event_date: str | None = None
    deadline: str | None = None
    is_due: bool = False


class CreatorExpenseCreateRequest(BaseModel):
    category: str = Field(default="Production", min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=300)
    amount_minor: int = Field(gt=0, le=100_000_000)
    currency: str = Field(default="GBP", min_length=3, max_length=10)
    project_id: str | None = None
    expense_date: datetime | None = None


class CreatorExpenseDto(BaseModel):
    id: str
    category: str
    description: str
    amount_minor: int
    currency: str
    project_id: str | None = None
    expense_date: datetime
    created_at: datetime


class DailyActivityItemDto(BaseModel):
    id: str
    date_label: str
    timestamp_iso: str
    kind: Literal["project", "booking", "income", "expense", "task", "message"]
    title: str
    detail: str
    status: str = ""
    amount_minor: int | None = None


class DailyActivityGroupDto(BaseModel):
    date: str
    completed_count: int
    ongoing_count: int
    items: list[DailyActivityItemDto]


class CreatorReportResponse(BaseModel):
    period: Literal["weekly", "monthly", "yearly"]
    period_label: str
    start_date: str
    end_date: str
    currency: str = "GBP"
    # Business & Project Activities
    clients_booked: int
    projects_worked_on: int
    completed_projects: int
    upcoming_projects: int
    projects_due: int
    overall_progress_percent: int
    projects: list[ReportProjectRowDto]
    # Financial Summary
    total_income_minor: int
    total_expenses_minor: int
    net_profit_minor: int
    outstanding_minor: int
    expenses: list[CreatorExpenseDto]
    # Daily Activities
    completed_activities_count: int
    ongoing_activities_count: int
    daily_activities: list[DailyActivityGroupDto]


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@router.get("/reports", response_model=CreatorReportResponse)
async def get_creator_reports(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Literal["weekly", "monthly", "yearly"] = Query(default="monthly"),
) -> CreatorReportResponse:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Reports are only available on the Creator Dashboard.",
        )

    now = datetime.now(timezone.utc)
    days_map = {"weekly": 7, "monthly": 30, "yearly": 365}
    labels_map = {
        "weekly": "Last 7 Days (Weekly)",
        "monthly": "Last 30 Days (Monthly)",
        "yearly": "Last 12 Months (Yearly)",
    }
    since = now - timedelta(days=days_map[period])
    today = now.date()

    # Scope projects to this creator (admins see all if inspecting)
    proj_stmt = select(ProjectModel).order_by(desc(ProjectModel.updated_at))
    if actor.role is not UserRole.ADMIN:
        proj_stmt = proj_stmt.where(ProjectModel.creator_id == str(actor.id))
    all_projects = list(await session.scalars(proj_stmt))
    project_ids = [p.id for p in all_projects]

    # Filter projects active/updated/created/scheduled within the period
    period_projects: list[ProjectModel] = []
    for p in all_projects:
        created = _aware(p.created_at)
        updated = _aware(p.updated_at)
        event_dt = _aware(p.event_date)
        if (
            (created and created >= since)
            or (updated and updated >= since)
            or (event_dt and event_dt >= since)
            or p.stage not in ("delivered", "closed")
        ):
            period_projects.append(p)

    # Enquiries / Bookings within the period
    enq_stmt = select(EnquiryModel).where(EnquiryModel.created_at >= since).order_by(desc(EnquiryModel.created_at))
    if actor.role is not UserRole.ADMIN:
        enq_stmt = enq_stmt.where(EnquiryModel.assigned_to == str(actor.id))
    period_enquiries = list(await session.scalars(enq_stmt))

    booked_client_keys: set[str] = set()
    for p in period_projects:
        if p.customer_id:
            booked_client_keys.add(p.customer_id)
        else:
            booked_client_keys.add(p.id)
    for e in period_enquiries:
        if e.status in ("booked", "converted", "qualified"):
            booked_client_keys.add((e.email or e.id).lower())

    completed_projects = [p for p in period_projects if p.stage in ("delivered", "closed")]
    upcoming_projects = [
        p
        for p in all_projects
        if p.stage not in ("delivered", "closed")
        and p.event_date is not None
        and (_aware(p.event_date) or now).date() >= today
    ]
    due_horizon = today + timedelta(days=7)
    projects_due = [
        p
        for p in all_projects
        if p.stage not in ("delivered", "closed")
        and (
            (p.deadline is not None and p.deadline <= due_horizon)
            or (p.event_date is not None and (_aware(p.event_date) or now).date() <= due_horizon)
        )
    ]

    progress_values = [STAGE_PROGRESS.get(p.stage, 25) for p in period_projects]
    overall_progress = round(sum(progress_values) / len(progress_values)) if progress_values else 0

    report_project_rows: list[ReportProjectRowDto] = []
    for p in period_projects[:30]:
        is_due = p in projects_due
        report_project_rows.append(
            ReportProjectRowDto(
                id=p.id,
                title=p.title,
                client_name=p.location or "Studio Project",
                event_type=p.event_type or "Studio",
                stage=p.stage,
                progress_percent=STAGE_PROGRESS.get(p.stage, 25),
                event_date=p.event_date.strftime("%-d %b %Y") if p.event_date else None,
                deadline=p.deadline.strftime("%-d %b %Y") if p.deadline else None,
                is_due=is_due,
            )
        )

    # Financial Summary: Invoices & Confirmed Payments
    total_income_minor = 0
    outstanding_minor = 0
    currency = "GBP"
    period_payments: list[PaymentModel] = []
    if project_ids:
        invoices = list(
            await session.scalars(
                select(InvoiceModel).where(InvoiceModel.project_id.in_(project_ids))
            )
        )
        inv_ids = [inv.id for inv in invoices]
        if invoices and invoices[0].currency:
            currency = invoices[0].currency

        all_payments: list[PaymentModel] = []
        all_lines: list[InvoiceLineItemModel] = []
        if inv_ids:
            all_payments = list(
                await session.scalars(
                    select(PaymentModel)
                    .where(PaymentModel.invoice_id.in_(inv_ids))
                    .order_by(desc(PaymentModel.created_at))
                )
            )
            all_lines = list(
                await session.scalars(
                    select(InvoiceLineItemModel).where(
                        InvoiceLineItemModel.invoice_id.in_(inv_ids)
                    )
                )
            )

        lines_by_inv: dict[str, int] = defaultdict(int)
        for ln in all_lines:
            lines_by_inv[ln.invoice_id] += int(ln.quantity * ln.unit_amount_minor)

        paid_by_inv: dict[str, int] = defaultdict(int)
        for pay in all_payments:
            if pay.status == "confirmed":
                paid_by_inv[pay.invoice_id] += int(pay.amount_minor)
                pay_dt = _aware(pay.created_at)
                if pay_dt and pay_dt >= since:
                    total_income_minor += int(pay.amount_minor)
                    period_payments.append(pay)

        for inv in invoices:
            if inv.status == "issued":
                inv_total = lines_by_inv.get(inv.id, 0)
                due = max(0, inv_total - paid_by_inv.get(inv.id, 0))
                outstanding_minor += due

    # Expenses logged by creator
    exp_stmt = (
        select(CreatorExpenseModel)
        .where(
            CreatorExpenseModel.creator_id == str(actor.id),
            CreatorExpenseModel.expense_date >= since,
        )
        .order_by(desc(CreatorExpenseModel.expense_date))
    )
    expense_rows = list(await session.scalars(exp_stmt))
    total_expenses_minor = sum(int(e.amount_minor) for e in expense_rows)
    net_profit_minor = total_income_minor - total_expenses_minor

    # Daily Activities Aggregation
    activity_items: list[tuple[datetime, DailyActivityItemDto, bool]] = []

    for p in period_projects:
        ts = _aware(p.updated_at) or _aware(p.created_at) or now
        is_done = p.stage in ("delivered", "closed")
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"proj-{p.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="project",
                    title=p.title,
                    detail=f"Project stage: {p.stage.replace('_', ' ').title()} ({STAGE_PROGRESS.get(p.stage, 25)}%)",
                    status="completed" if is_done else "ongoing",
                ),
                is_done,
            )
        )

    for enq in period_enquiries:
        ts = _aware(enq.created_at) or now
        is_done = enq.status in ("booked", "converted", "closed")
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"enq-{enq.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="booking",
                    title=f"Client Enquiry — {enq.first_name} {enq.last_name}".strip(),
                    detail=f"{enq.event_type or 'Booking'} • Status: {enq.status.replace('_', ' ').title()}",
                    status="completed" if is_done else "ongoing",
                ),
                is_done,
            )
        )

    for pay in period_payments:
        ts = _aware(pay.created_at) or now
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"pay-{pay.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="income",
                    title="Client Payment Confirmed",
                    detail=f"Method: {pay.method.replace('_', ' ').title()}",
                    status="completed",
                    amount_minor=int(pay.amount_minor),
                ),
                True,
            )
        )

    for exp in expense_rows:
        ts = _aware(exp.expense_date) or now
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"exp-{exp.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="expense",
                    title=f"Expense ({exp.category})",
                    detail=exp.description,
                    status="completed",
                    amount_minor=-int(exp.amount_minor),
                ),
                True,
            )
        )

    if project_ids:
        task_rows = list(
            await session.scalars(
                select(ProjectTaskModel)
                .where(
                    ProjectTaskModel.project_id.in_(project_ids),
                    ProjectTaskModel.created_at >= since,
                )
                .order_by(desc(ProjectTaskModel.created_at))
                .limit(20)
            )
        )
        for t in task_rows:
            ts = _aware(t.created_at) or now
            is_done = t.status == "completed"
            activity_items.append(
                (
                    ts,
                    DailyActivityItemDto(
                        id=f"task-{t.id}",
                        date_label=ts.strftime("%a, %-d %b %Y"),
                        timestamp_iso=ts.isoformat(),
                        kind="task",
                        title=t.title,
                        detail=f"Task status: {t.status.replace('_', ' ').title()}",
                        status="completed" if is_done else "ongoing",
                    ),
                    is_done,
                )
            )

        msg_rows = list(
            await session.scalars(
                select(DirectMessageModel)
                .where(
                    DirectMessageModel.project_id.in_(project_ids),
                    DirectMessageModel.created_at >= since,
                )
                .order_by(desc(DirectMessageModel.created_at))
                .limit(15)
            )
        )
        for m in msg_rows:
            ts = _aware(m.created_at) or now
            activity_items.append(
                (
                    ts,
                    DailyActivityItemDto(
                        id=f"msg-{m.id}",
                        date_label=ts.strftime("%a, %-d %b %Y"),
                        timestamp_iso=ts.isoformat(),
                        kind="message",
                        title=f"Message on {m.project_title or 'Project'}",
                        detail=f"{m.sender_name}: {m.body[:100]}",
                        status="completed",
                    ),
                    True,
                )
            )

    activity_items.sort(key=lambda x: x[0], reverse=True)

    grouped_map: dict[str, list[tuple[DailyActivityItemDto, bool]]] = {}
    for _ts, item, is_done in activity_items[:60]:
        grouped_map.setdefault(item.date_label, []).append((item, is_done))

    daily_groups = [
        DailyActivityGroupDto(
            date=date_key,
            completed_count=sum(1 for _, d in pairs if d),
            ongoing_count=sum(1 for _, d in pairs if not d),
            items=[it for it, _ in pairs],
        )
        for date_key, pairs in grouped_map.items()
    ]

    return CreatorReportResponse(
        period=period,
        period_label=labels_map[period],
        start_date=since.strftime("%-d %b %Y"),
        end_date=now.strftime("%-d %b %Y"),
        currency=currency,
        clients_booked=len(booked_client_keys),
        projects_worked_on=len(period_projects),
        completed_projects=len(completed_projects),
        upcoming_projects=len(upcoming_projects),
        projects_due=len(projects_due),
        overall_progress_percent=overall_progress,
        projects=report_project_rows,
        total_income_minor=total_income_minor,
        total_expenses_minor=total_expenses_minor,
        net_profit_minor=net_profit_minor,
        outstanding_minor=outstanding_minor,
        expenses=[
            CreatorExpenseDto(
                id=e.id,
                category=e.category,
                description=e.description,
                amount_minor=e.amount_minor,
                currency=e.currency,
                project_id=e.project_id,
                expense_date=e.expense_date,
                created_at=e.created_at,
            )
            for e in expense_rows
        ],
        completed_activities_count=sum(1 for _, _, d in activity_items if d),
        ongoing_activities_count=sum(1 for _, _, d in activity_items if not d),
        daily_activities=daily_groups,
    )


@router.post("/expenses", response_model=CreatorExpenseDto, status_code=status.HTTP_201_CREATED)
async def create_creator_expense(
    body: CreatorExpenseCreateRequest,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreatorExpenseDto:
    if actor.role is UserRole.CUSTOMER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only creators and studio admins can log business expenses.",
        )
    now = datetime.now(timezone.utc)
    row = CreatorExpenseModel(
        id=f"exp-{uuid4().hex[:12]}",
        creator_id=str(actor.id),
        project_id=body.project_id,
        category=body.category.strip(),
        description=body.description.strip(),
        amount_minor=body.amount_minor,
        currency=body.currency.strip().upper() or "GBP",
        expense_date=body.expense_date or now,
        created_at=now,
    )
    session.add(row)
    await session.commit()
    return CreatorExpenseDto(
        id=row.id,
        category=row.category,
        description=row.description,
        amount_minor=row.amount_minor,
        currency=row.currency,
        project_id=row.project_id,
        expense_date=row.expense_date,
        created_at=row.created_at,
    )


@router.delete("/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_creator_expense(
    expense_id: str,
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    row = await session.get(CreatorExpenseModel, expense_id)
    if row is None:
        return
    if actor.role is not UserRole.ADMIN and row.creator_id != str(actor.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed.")
    await session.delete(row)
    await session.commit()
