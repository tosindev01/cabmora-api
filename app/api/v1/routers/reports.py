"""Creator Reports & Studio Expenses router (Weekly, Monthly, Yearly).

Creator-only business intelligence backed strictly by live PostgreSQL data:
- Business & Project Activities (clients booked, worked on, completed, upcoming, due, overall progress)
- Financial Summary (total income, total expenses, net profit, outstanding invoices)
- Day-to-day Activity Timeline (completed & ongoing work + business events)
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentActiveUserDep, OptionalStorageDep
from app.domain.entities.user import UserRole
from app.infrastructure.database import get_session
from app.infrastructure.documents.reportlab_report_renderer import (
    render_creator_report_csv,
    render_creator_report_pdf,
)
from app.infrastructure.models.collaboration import DirectMessageModel, ProjectTaskModel
from app.infrastructure.models.creator_studio import CreatorStudioModel
from app.infrastructure.models.enquiry import EnquiryModel
from app.infrastructure.models.expense import CreatorExpenseModel
from app.infrastructure.models.invoice import InvoiceLineItemModel, InvoiceModel, PaymentModel
from app.infrastructure.models.partnerships import (
    CollaborationPaymentModel,
    CreatorCollaborationModel,
)
from app.infrastructure.models.project import ProjectModel
from app.infrastructure.models.user import UserModel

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


class CashFlowBucketDto(BaseModel):
    label: str
    inflow_minor: int
    outflow_minor: int
    net_minor: int


class CashFlowEntryDto(BaseModel):
    id: str
    date: str
    timestamp_iso: str
    direction: Literal["in", "out"]
    category: str
    title: str
    reference: str
    amount_minor: int
    running_balance_minor: int


class ReportInvoiceRowDto(BaseModel):
    id: str
    number: str
    project_id: str
    project_title: str
    client_name: str
    status: str
    settlement: str
    total_minor: int
    paid_minor: int
    balance_due_minor: int
    currency: str
    due_at: str | None = None
    created_at: str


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
    # Financial Summary & Cash Flow
    total_income_minor: int
    total_expenses_minor: int
    net_profit_minor: int
    outstanding_minor: int
    expenses: list[CreatorExpenseDto]
    cash_flow_series: list[CashFlowBucketDto] = Field(default_factory=list)
    cash_flow_entries: list[CashFlowEntryDto] = Field(default_factory=list)
    invoices: list[ReportInvoiceRowDto] = Field(default_factory=list)
    # Daily Activities
    completed_activities_count: int
    ongoing_activities_count: int
    daily_activities: list[DailyActivityGroupDto]


def _aware(dt: datetime | date | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    # Plain `date` (e.g. ProjectModel.event_date / deadline) -> midnight UTC datetime
    return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)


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
    proj_stmt = select(ProjectModel).order_by(desc(ProjectModel.created_at))
    if actor.role is not UserRole.ADMIN:
        proj_stmt = proj_stmt.where(ProjectModel.creator_id == str(actor.id))
    all_projects = list(await session.scalars(proj_stmt))
    project_ids = [p.id for p in all_projects]

    # Filter projects active/created/scheduled within the period
    period_projects: list[ProjectModel] = []
    for p in all_projects:
        created = _aware(p.created_at)
        event_dt = _aware(p.event_date)
        if (
            (created and created >= since)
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
        if (p.stage or "") not in ("delivered", "closed")
        and (
            (p.deadline is not None and (_aware(p.deadline) or now).date() <= due_horizon)
            or (p.event_date is not None and (_aware(p.event_date) or now).date() <= due_horizon)
        )
    ]

    progress_values = [STAGE_PROGRESS.get(p.stage, 25) for p in period_projects]
    overall_progress = round(sum(progress_values) / len(progress_values)) if progress_values else 0

    projects_by_id = {p.id: p for p in all_projects}
    customer_ids = {p.customer_id for p in all_projects if p.customer_id}
    customers_by_id: dict[str, UserModel] = {}
    if customer_ids:
        cust_rows = list(
            await session.scalars(select(UserModel).where(UserModel.id.in_(customer_ids)))
        )
        customers_by_id = {u.id: u for u in cust_rows}

    report_project_rows: list[ReportProjectRowDto] = []
    for p in period_projects[:30]:
        is_due = p in projects_due
        cust = customers_by_id.get(p.customer_id) if p.customer_id else None
        client_label = (
            f"{cust.first_name} {cust.last_name}".strip()
            if cust
            else (p.location or "Studio Client")
        )
        report_project_rows.append(
            ReportProjectRowDto(
                id=p.id,
                title=p.title,
                client_name=client_label,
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
    invoices_by_id: dict[str, InvoiceModel] = {}
    report_invoice_rows: list[ReportInvoiceRowDto] = []
    if project_ids:
        invoices = list(
            await session.scalars(
                select(InvoiceModel)
                .where(InvoiceModel.project_id.in_(project_ids))
                .order_by(desc(InvoiceModel.created_at))
            )
        )
        invoices_by_id = {inv.id: inv for inv in invoices}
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
            if pay.status in ("confirmed", "pending"):
                paid_by_inv[pay.invoice_id] += int(pay.amount_minor)
                pay_dt = _aware(pay.created_at)
                if pay_dt and pay_dt >= since:
                    total_income_minor += int(pay.amount_minor)
                    period_payments.append(pay)

        for inv in invoices:
            inv_total = lines_by_inv.get(inv.id, 0)
            inv_paid = paid_by_inv.get(inv.id, 0)
            inv_due = max(0, inv_total - inv_paid)
            if inv.status == "issued":
                outstanding_minor += inv_due

            if inv.status in ("draft", "void"):
                settlement = "not_applicable"
            elif inv_due == 0 and inv_total > 0:
                settlement = "paid"
            elif inv_paid > 0:
                settlement = "partial"
            elif inv.due_at and (_aware(inv.due_at) or now) < now:
                settlement = "overdue"
            else:
                settlement = "unpaid"

            proj_row = projects_by_id.get(inv.project_id)
            cust = customers_by_id.get(inv.customer_id) if inv.customer_id else None
            client_name = (
                f"{cust.first_name} {cust.last_name}".strip()
                if cust
                else (proj_row.title if proj_row else "Studio Client")
            )
            inv_number = inv.number or f"DRAFT-{inv.id[:8].upper()}"
            report_invoice_rows.append(
                ReportInvoiceRowDto(
                    id=inv.id,
                    number=inv_number,
                    project_id=inv.project_id,
                    project_title=(proj_row.title if proj_row and proj_row.title else "Studio Project"),
                    client_name=client_name,
                    status=inv.status or "draft",
                    settlement=settlement,
                    total_minor=inv_total,
                    paid_minor=inv_paid,
                    balance_due_minor=inv_due if inv.status != "void" else 0,
                    currency=inv.currency or currency,
                    due_at=inv.due_at.strftime("%-d %b %Y") if inv.due_at else None,
                    created_at=(_aware(inv.created_at) or now).strftime("%-d %b %Y"),
                )
            )

    # Collaboration Income received as collaborator within this period
    collab_income_rows = list(
        await session.scalars(
            select(CollaborationPaymentModel)
            .where(
                CollaborationPaymentModel.payee_id == str(actor.id),
                CollaborationPaymentModel.paid_at >= since,
            )
            .order_by(desc(CollaborationPaymentModel.paid_at))
        )
    )
    collab_titles: dict[str, str] = {}
    if collab_income_rows:
        c_ids = {cp.collaboration_id for cp in collab_income_rows}
        c_rows = list(
            await session.scalars(
                select(CreatorCollaborationModel).where(
                    CreatorCollaborationModel.id.in_(c_ids)
                )
            )
        )
        collab_titles = {c.id: c.title for c in c_rows}
        for cp in collab_income_rows:
            total_income_minor += int(cp.amount_minor or 0)

    # Expenses logged by creator (includes Collaborator Payouts recorded in Collaborate)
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

    # ── Cash Flow Time-Series Buckets (Weekly=7 days, Monthly=5 weeks, Yearly=12 months) ──
    bucket_defs: list[tuple[str, datetime, datetime]] = []
    if period == "weekly":
        for i in range(6, -1, -1):
            day_start = (now - timedelta(days=i)).replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = day_start + timedelta(days=1)
            bucket_defs.append((day_start.strftime("%a %-d"), day_start, day_end))
    elif period == "monthly":
        for i in range(4, -1, -1):
            wk_end = (now - timedelta(days=i * 6)).replace(hour=23, minute=59, second=59, microsecond=0)
            wk_start = (wk_end - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
            bucket_defs.append((f"{wk_start.strftime('%-d %b')}", wk_start, wk_end + timedelta(seconds=1)))
    else:
        year = now.year
        month = now.month
        months_list: list[tuple[int, int]] = []
        for _ in range(12):
            months_list.append((year, month))
            month -= 1
            if month == 0:
                month = 12
                year -= 1
        months_list.reverse()
        for y, m in months_list:
            m_start = datetime(y, m, 1, tzinfo=timezone.utc)
            m_end = (
                datetime(y + 1, 1, 1, tzinfo=timezone.utc)
                if m == 12
                else datetime(y, m + 1, 1, tzinfo=timezone.utc)
            )
            bucket_defs.append((m_start.strftime("%b '%y"), m_start, m_end))

    cash_flow_series: list[CashFlowBucketDto] = []
    for label, b_start, b_end in bucket_defs:
        inflow = sum(
            int(p.amount_minor)
            for p in period_payments
            if (dt := _aware(p.created_at)) is not None and b_start <= dt < b_end
        ) + sum(
            int(cp.amount_minor or 0)
            for cp in collab_income_rows
            if (dt := _aware(cp.paid_at)) is not None and b_start <= dt < b_end
        )
        outflow = sum(
            int(e.amount_minor)
            for e in expense_rows
            if (dt := _aware(e.expense_date)) is not None and b_start <= dt < b_end
        )
        cash_flow_series.append(
            CashFlowBucketDto(
                label=label,
                inflow_minor=inflow,
                outflow_minor=outflow,
                net_minor=inflow - outflow,
            )
        )

    # ── Chronological Cash Flow Statement Ledger (with Running Net Balance) ──
    raw_cf: list[tuple[datetime, Literal["in", "out"], str, str, str, str, int]] = []
    for pay in period_payments:
        dt = _aware(pay.created_at) or now
        inv_obj = invoices_by_id.get(pay.invoice_id)
        proj_obj = projects_by_id.get(inv_obj.project_id) if inv_obj else None
        inv_ref = (
            (inv_obj.number if inv_obj and inv_obj.number else None)
            or pay.reference
            or pay.id[:8]
        )
        method_label = (pay.method or "other").replace("_", " ").title()
        raw_cf.append(
            (
                dt,
                "in",
                f"cf-in-{pay.id}",
                "Invoice Payment" if pay.status == "confirmed" else "Payment (Pending)",
                f"{(proj_obj.title if proj_obj and proj_obj.title else 'Client Invoice')} ({method_label})",
                inv_ref,
                int(pay.amount_minor or 0),
            )
        )
    for cp in collab_income_rows:
        dt = _aware(cp.paid_at) or now
        c_title = collab_titles.get(cp.collaboration_id, "Creator Collaboration")
        kind_label = (cp.kind or "payment").replace("_", " ").title()
        raw_cf.append(
            (
                dt,
                "in",
                f"cf-collab-in-{cp.id}",
                "Collaboration Income",
                f"{c_title} ({kind_label})",
                cp.reference or f"COL-{cp.id[:8].upper()}",
                int(cp.amount_minor or 0),
            )
        )
    for exp in expense_rows:
        dt = _aware(exp.expense_date) or now
        proj_obj = projects_by_id.get(exp.project_id) if exp.project_id else None
        raw_cf.append(
            (
                dt,
                "out",
                f"cf-out-{exp.id}",
                exp.category or "General",
                exp.description or "Studio Expense",
                (proj_obj.title if proj_obj and proj_obj.title else "Studio Expense"),
                int(exp.amount_minor or 0),
            )
        )

    raw_cf.sort(key=lambda item: item[0])
    running = 0
    cf_entries_asc: list[CashFlowEntryDto] = []
    for dt, direction, cid, cat, title, ref, amt in raw_cf:
        running += amt if direction == "in" else -amt
        cf_entries_asc.append(
            CashFlowEntryDto(
                id=cid,
                date=dt.strftime("%-d %b %Y"),
                timestamp_iso=dt.isoformat(),
                direction=direction,
                category=cat,
                title=title,
                reference=ref,
                amount_minor=amt,
                running_balance_minor=running,
            )
        )
    cash_flow_entries = list(reversed(cf_entries_asc))

    # Daily Activities Aggregation
    activity_items: list[tuple[datetime, DailyActivityItemDto, bool]] = []

    for p in period_projects:
        ts = _aware(p.created_at) or now
        stage_val = p.stage or "draft"
        is_done = stage_val in ("delivered", "closed")
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"proj-{p.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="project",
                    title=p.title or "Studio Project",
                    detail=f"Project stage: {stage_val.replace('_', ' ').title()} ({STAGE_PROGRESS.get(stage_val, 25)}%)",
                    status="completed" if is_done else "ongoing",
                ),
                is_done,
            )
        )

    for enq in period_enquiries:
        ts = _aware(enq.created_at) or now
        enq_status = enq.status or "new"
        is_done = enq_status in ("booked", "converted", "closed", "won")
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"enq-{enq.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="booking",
                    title=f"Client Enquiry — {(enq.first_name or '')} {(enq.last_name or '')}".strip(),
                    detail=f"{enq.event_type or 'Booking'} • Status: {enq_status.replace('_', ' ').title()}",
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
                    title="Client Payment Confirmed" if pay.status == "confirmed" else "Client Payment Recorded",
                    detail=f"Method: {(pay.method or 'other').replace('_', ' ').title()}",
                    status="completed" if pay.status == "confirmed" else "ongoing",
                    amount_minor=int(pay.amount_minor or 0),
                ),
                pay.status == "confirmed",
            )
        )

    for cp in collab_income_rows:
        ts = _aware(cp.paid_at) or now
        c_title = collab_titles.get(cp.collaboration_id, "Creator Collaboration")
        activity_items.append(
            (
                ts,
                DailyActivityItemDto(
                    id=f"collab-pay-{cp.id}",
                    date_label=ts.strftime("%a, %-d %b %Y"),
                    timestamp_iso=ts.isoformat(),
                    kind="income",
                    title=f"Collaboration {cp.kind.replace('_', ' ').title()} Received",
                    detail=f"{c_title} • {(cp.method or 'bank_transfer').replace('_', ' ').title()}",
                    status="completed" if cp.status == "confirmed" else "ongoing",
                    amount_minor=int(cp.amount_minor or 0),
                ),
                cp.status == "confirmed",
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
                    title=f"Expense ({exp.category or 'General'})",
                    detail=exp.description or "",
                    status="completed",
                    amount_minor=-int(exp.amount_minor or 0),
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
        cash_flow_series=cash_flow_series,
        cash_flow_entries=cash_flow_entries,
        invoices=report_invoice_rows,
        completed_activities_count=sum(1 for _, _, d in activity_items if d),
        ongoing_activities_count=sum(1 for _, _, d in activity_items if not d),
        daily_activities=daily_groups,
    )


@router.get("/reports/pdf")
async def download_creator_report_pdf(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: OptionalStorageDep = None,
    period: Literal["weekly", "monthly", "yearly"] = Query(default="monthly"),
) -> Response:
    """Download the full Creator Studio Report (Cash Flow, Invoices, Expenses, Projects) as a branded PDF."""
    report = await get_creator_reports(actor=actor, session=session, period=period)
    studio = await session.get(CreatorStudioModel, str(actor.id))
    studio_name = (
        (studio.studio_name if studio and studio.studio_name else None)
        or actor.full_name
        or "Cabmora Studio"
    )
    logo_bytes: bytes | None = None
    if actor.avatar_key and storage is not None:
        try:
            logo_bytes = await storage.read(key=actor.avatar_key)
        except Exception:
            logo_bytes = None

    pdf_bytes = render_creator_report_pdf(
        report,
        studio_name=studio_name,
        creator_name=actor.full_name or actor.email,
        creator_email=actor.email,
        logo_bytes=logo_bytes,
    )
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"cabmora-studio-report-{period}-{stamp}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/csv")
async def download_creator_report_csv(
    actor: CurrentActiveUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Literal["weekly", "monthly", "yearly"] = Query(default="monthly"),
) -> Response:
    """Export the full Creator Studio Report (Summary, Cash Flow, Invoices, Expenses, Projects) as CSV."""
    report = await get_creator_reports(actor=actor, session=session, period=period)
    studio = await session.get(CreatorStudioModel, str(actor.id))
    studio_name = (
        (studio.studio_name if studio and studio.studio_name else None)
        or actor.full_name
        or "Cabmora Studio"
    )
    csv_bytes = render_creator_report_csv(report, studio_name=studio_name)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"cabmora-studio-report-{period}-{stamp}.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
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
