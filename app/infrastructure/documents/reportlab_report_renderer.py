"""Branded Creator Studio Financial, Cash Flow & Activity Report renderer (PDF & CSV).

Generates:
1. An executive-ready A4 PDF using ReportLab with Cabmora's deep forest & warm gold
   branding, creator studio logo/monogram, KPI summary cards, cash flow trend table,
   cash flow statement ledger with running balance, client invoices, expenses, and
   project pipeline with automatic multi-page continuation.
2. A UTF-8-BOM CSV workbook cleanly structured for Excel, Google Sheets, and Numbers.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from io import BytesIO, StringIO
from typing import Any

from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdfcanvas

FOREST = colors.Color(0.043, 0.122, 0.102)       # #0B1F1A
GOLD = colors.Color(0.788, 0.659, 0.416)         # #C9A86A
GOLD_PALE = colors.Color(0.976, 0.961, 0.929)    # #F9F5ED
CANVAS = colors.Color(0.984, 0.976, 0.961)       # #FBF9F5
INK = colors.Color(0.082, 0.075, 0.063)          # #151310
MUTED = colors.Color(0.42, 0.40, 0.37)
RULE = colors.Color(0.88, 0.86, 0.82)
EMERALD = colors.Color(0.078, 0.478, 0.306)
AMBER = colors.Color(0.68, 0.39, 0.08)
CRIMSON = colors.Color(0.72, 0.16, 0.16)

PAGE_W, PAGE_H = A4
MARGIN = 15 * mm
CONTENT_W = PAGE_W - 2 * MARGIN
BOTTOM_FLOOR = 20 * mm

_SYMBOLS = {"GBP": "£", "USD": "$", "EUR": "€", "NGN": "NGN ", "CAD": "CA$", "AUD": "A$"}


def _money(minor: int, currency: str) -> str:
    cur = (currency or "GBP").upper()
    sign = "-" if minor < 0 else ""
    abs_val = abs(minor) / 100
    sym = _SYMBOLS.get(cur)
    body = f"{abs_val:,.2f}"
    return f"{sign}{sym}{body}" if sym else f"{sign}{cur} {body}"


def _clip(text: str, max_chars: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_chars:
        return clean
    return clean[: max(1, max_chars - 1)] + "…"


def _initials(name: str) -> str:
    parts = [p for p in (name or "CM").strip().split() if p]
    if not parts:
        return "CM"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _prepare_logo(logo_bytes: bytes | None) -> ImageReader | None:
    if not logo_bytes:
        return None
    try:
        img = Image.open(BytesIO(logo_bytes))
        img = ImageOps.exif_transpose(img).convert("RGBA")
        bg = Image.new("RGBA", img.size, (11, 31, 26, 255))
        bg.paste(img, mask=img.split()[-1])
        out = BytesIO()
        bg.convert("RGB").save(out, format="PNG")
        out.seek(0)
        return ImageReader(out)
    except Exception:
        return None


def render_creator_report_pdf(
    report: Any,
    *,
    studio_name: str,
    creator_name: str,
    creator_email: str,
    logo_bytes: bytes | None = None,
) -> bytes:
    """Render a multi-page branded Creator Studio Financial & Activity Report PDF."""
    buf = BytesIO()
    c = pdfcanvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"{studio_name} — {report.period_label} Report")
    c.setAuthor(studio_name)

    cur = report.currency or "GBP"
    generated_str = datetime.now(timezone.utc).strftime("%-d %b %Y, %H:%M UTC")
    page_num = 1

    def draw_footer() -> None:
        c.saveState()
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(MARGIN, 14 * mm, PAGE_W - MARGIN, 14 * mm)
        c.setFont("Helvetica", 8)
        c.setFillColor(MUTED)
        c.drawString(
            MARGIN,
            9.5 * mm,
            f"{_clip(studio_name, 48)}  •  {report.period_label} ({report.start_date} – {report.end_date})",
        )
        c.drawRightString(PAGE_W - MARGIN, 9.5 * mm, f"Generated {generated_str}  •  Page {page_num}")
        c.restoreState()

    def new_page() -> float:
        nonlocal page_num
        draw_footer()
        c.showPage()
        page_num += 1
        # Compact continuation header
        c.setFillColor(FOREST)
        c.rect(0, PAGE_H - 14 * mm, PAGE_W, 14 * mm, fill=1, stroke=0)
        c.setFillColor(GOLD)
        c.rect(0, PAGE_H - 15 * mm, PAGE_W, 1 * mm, fill=1, stroke=0)
        c.setFont("Helvetica-Bold", 9)
        c.setFillColor(colors.white)
        c.drawString(MARGIN, PAGE_H - 9.5 * mm, f"{_clip(studio_name, 55)} — STUDIO REPORT")
        c.setFont("Helvetica", 8.5)
        c.setFillColor(GOLD)
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - 9.5 * mm, report.period_label)
        return PAGE_H - 23 * mm

    def ensure_space(current_y: float, needed: float) -> float:
        if current_y - needed < BOTTOM_FLOOR:
            return new_page()
        return current_y

    # ── Page 1 Masthead Banner ─────────────────────────────────────────────
    banner_h = 34 * mm
    c.setFillColor(FOREST)
    c.rect(0, PAGE_H - banner_h, PAGE_W, banner_h, fill=1, stroke=0)
    c.setFillColor(GOLD)
    c.rect(0, PAGE_H - banner_h - 1.4 * mm, PAGE_W, 1.4 * mm, fill=1, stroke=0)

    logo_x = MARGIN
    logo_size = 18 * mm
    logo_y = PAGE_H - banner_h + (banner_h - logo_size) / 2
    logo_img = _prepare_logo(logo_bytes)
    if logo_img is not None:
        c.drawImage(logo_img, logo_x, logo_y, width=logo_size, height=logo_size, preserveAspectRatio=True, mask="auto")
    else:
        c.setFillColor(colors.Color(0.082, 0.192, 0.161))
        c.setStrokeColor(GOLD)
        c.setLineWidth(1.2)
        c.roundRect(logo_x, logo_y, logo_size, logo_size, 4, fill=1, stroke=1)
        c.setFont("Helvetica-Bold", 13)
        c.setFillColor(GOLD)
        c.drawCentredString(logo_x + logo_size / 2, logo_y + 6.3 * mm, _initials(studio_name))

    text_x = logo_x + logo_size + 5 * mm
    c.setFont("Helvetica-Bold", 15)
    c.setFillColor(colors.white)
    c.drawString(text_x, PAGE_H - 13 * mm, _clip(studio_name, 40))
    c.setFont("Helvetica", 9)
    c.setFillColor(colors.Color(0.86, 0.85, 0.82))
    c.drawString(text_x, PAGE_H - 18.8 * mm, _clip(f"{creator_name}  •  {creator_email}", 56))
    c.setFont("Helvetica-Bold", 8)
    c.setFillColor(GOLD)
    c.drawString(text_x, PAGE_H - 25.2 * mm, "CABMORA FLOW  •  FINANCIAL, CASH FLOW & ACTIVITY REPORT")

    # Right side report period metadata
    c.setFont("Helvetica-Bold", 10.5)
    c.setFillColor(colors.white)
    c.drawRightString(PAGE_W - MARGIN, PAGE_H - 13.5 * mm, report.period_label)
    c.setFont("Helvetica", 8.5)
    c.setFillColor(GOLD)
    c.drawRightString(PAGE_W - MARGIN, PAGE_H - 19 * mm, f"{report.start_date} – {report.end_date}")
    c.setFont("Helvetica", 7.8)
    c.setFillColor(colors.Color(0.80, 0.79, 0.76))
    c.drawRightString(PAGE_W - MARGIN, PAGE_H - 24.5 * mm, f"Currency: {cur}")

    y = PAGE_H - banner_h - 10 * mm

    def draw_section_heading(title: str, subtitle: str | None = None) -> None:
        nonlocal y
        y = ensure_space(y, 18 * mm)
        c.setFont("Helvetica-Bold", 10.5)
        c.setFillColor(FOREST)
        c.drawString(MARGIN, y, title.upper())
        if subtitle:
            c.setFont("Helvetica", 8.2)
            c.setFillColor(MUTED)
            c.drawRightString(PAGE_W - MARGIN, y, subtitle)
        y -= 2.5 * mm
        c.setStrokeColor(GOLD)
        c.setLineWidth(0.9)
        c.line(MARGIN, y, PAGE_W - MARGIN, y)
        y -= 5 * mm

    def draw_table(
        headers: list[tuple[str, float, str]],
        rows: list[list[tuple[str, Any]]],
        empty_message: str,
    ) -> None:
        nonlocal y
        row_h = 6.8 * mm
        header_h = 7.4 * mm

        def draw_header_bar() -> None:
            nonlocal y
            c.setFillColor(FOREST)
            c.rect(MARGIN, y - header_h + 1.5 * mm, CONTENT_W, header_h, fill=1, stroke=0)
            c.setFont("Helvetica-Bold", 7.8)
            c.setFillColor(colors.white)
            cx = MARGIN
            for label, width, align in headers:
                if align == "right":
                    c.drawRightString(cx + width - 2 * mm, y - 3.6 * mm, label)
                else:
                    c.drawString(cx + 2 * mm, y - 3.6 * mm, label)
                cx += width
            y -= header_h

        y = ensure_space(y, header_h + row_h + 2 * mm)
        draw_header_bar()

        if not rows:
            c.setFillColor(CANVAS)
            c.rect(MARGIN, y - row_h + 1.5 * mm, CONTENT_W, row_h, fill=1, stroke=0)
            c.setFont("Helvetica-Oblique", 8.2)
            c.setFillColor(MUTED)
            c.drawString(MARGIN + 2.5 * mm, y - 3.5 * mm, empty_message)
            y -= row_h + 4 * mm
            return

        for idx, row in enumerate(rows):
            if y - row_h < BOTTOM_FLOOR:
                y = new_page()
                draw_header_bar()
            if idx % 2 == 1:
                c.setFillColor(CANVAS)
                c.rect(MARGIN, y - row_h + 1.5 * mm, CONTENT_W, row_h, fill=1, stroke=0)
            c.setStrokeColor(RULE)
            c.setLineWidth(0.35)
            c.line(MARGIN, y - row_h + 1.5 * mm, PAGE_W - MARGIN, y - row_h + 1.5 * mm)

            cx = MARGIN
            for col_i, (_, width, align) in enumerate(headers):
                val, color_override = row[col_i]
                is_bold = col_i == 0 or color_override is not None
                c.setFont("Helvetica-Bold" if is_bold else "Helvetica", 8)
                c.setFillColor(color_override or INK)
                if align == "right":
                    c.drawRightString(cx + width - 2 * mm, y - 3.5 * mm, val)
                else:
                    c.drawString(cx + 2 * mm, y - 3.5 * mm, val)
                cx += width
            y -= row_h
        y -= 5 * mm

    # ── 1. Executive Financial & Cash Flow KPIs ────────────────────────────
    draw_section_heading("1. Cash Flow & Financial Summary", f"{report.start_date} – {report.end_date}")
    card_gap = 3.5 * mm
    card_w = (CONTENT_W - 3 * card_gap) / 4
    card_h = 20 * mm
    y = ensure_space(y, card_h + 4 * mm)

    fin_cards = [
        ("CASH IN (INCOME)", _money(report.total_income_minor, cur), EMERALD, "Payments recorded"),
        ("CASH OUT (EXPENSES)", _money(report.total_expenses_minor, cur), CRIMSON, f"{len(report.expenses)} expense(s)"),
        (
            "NET CASH FLOW",
            f"{'+' if report.net_profit_minor >= 0 else ''}{_money(report.net_profit_minor, cur)}",
            EMERALD if report.net_profit_minor >= 0 else CRIMSON,
            "Cash In minus Cash Out",
        ),
        ("RECEIVABLES", _money(report.outstanding_minor, cur), AMBER, "Unpaid issued invoices"),
    ]
    for i, (label, value, val_color, note) in enumerate(fin_cards):
        x = MARGIN + i * (card_w + card_gap)
        c.setFillColor(GOLD_PALE if i == 2 else CANVAS)
        c.setStrokeColor(GOLD if i == 2 else RULE)
        c.setLineWidth(0.8 if i == 2 else 0.5)
        c.roundRect(x, y - card_h, card_w, card_h, 4, fill=1, stroke=1)
        c.setFont("Helvetica-Bold", 7)
        c.setFillColor(MUTED)
        c.drawString(x + 3 * mm, y - 5.2 * mm, label)
        c.setFont("Helvetica-Bold", 12)
        c.setFillColor(val_color)
        c.drawString(x + 3 * mm, y - 12.2 * mm, value)
        c.setFont("Helvetica", 7.2)
        c.setFillColor(MUTED)
        c.drawString(x + 3 * mm, y - 17 * mm, note)
    y -= card_h + 7 * mm

    # ── 2. Business & Project Activity KPIs ────────────────────────────────
    draw_section_heading("2. Business & Project Activities", f"Overall progress: {report.overall_progress_percent}%")
    stat_gap = 2.5 * mm
    stat_w = (CONTENT_W - 4 * stat_gap) / 5
    stat_h = 16 * mm
    y = ensure_space(y, stat_h + 4 * mm)

    act_stats = [
        ("CLIENTS BOOKED", str(report.clients_booked)),
        ("PROJECTS WORKED", str(report.projects_worked_on)),
        ("COMPLETED", str(report.completed_projects)),
        ("UPCOMING", str(report.upcoming_projects)),
        ("DUE SOON (7D)", str(report.projects_due)),
    ]
    for i, (label, value) in enumerate(act_stats):
        x = MARGIN + i * (stat_w + stat_gap)
        c.setFillColor(CANVAS)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.roundRect(x, y - stat_h, stat_w, stat_h, 3.5, fill=1, stroke=1)
        c.setFont("Helvetica-Bold", 6.6)
        c.setFillColor(MUTED)
        c.drawString(x + 2.5 * mm, y - 4.8 * mm, label)
        c.setFont("Helvetica-Bold", 13)
        c.setFillColor(INK)
        c.drawString(x + 2.5 * mm, y - 12.2 * mm, value)
    y -= stat_h + 7 * mm

    # ── 3. Cash Flow Breakdown by Period ───────────────────────────────────
    draw_section_heading("3. Cash Flow Breakdown by Period", f"{len(report.cash_flow_series)} interval(s)")
    series_headers = [
        ("PERIOD", CONTENT_W * 0.34, "left"),
        ("CASH IN", CONTENT_W * 0.22, "right"),
        ("CASH OUT", CONTENT_W * 0.22, "right"),
        ("NET CASH FLOW", CONTENT_W * 0.22, "right"),
    ]
    series_rows = [
        [
            (b.label, None),
            (_money(b.inflow_minor, cur), EMERALD if b.inflow_minor > 0 else MUTED),
            (_money(b.outflow_minor, cur), CRIMSON if b.outflow_minor > 0 else MUTED),
            (
                f"{'+' if b.net_minor > 0 else ''}{_money(b.net_minor, cur)}",
                EMERALD if b.net_minor > 0 else (CRIMSON if b.net_minor < 0 else MUTED),
            ),
        ]
        for b in report.cash_flow_series
    ]
    draw_table(series_headers, series_rows, "No cash flow intervals recorded.")

    # ── 4. Cash Flow Statement Ledger ──────────────────────────────────────
    draw_section_heading("4. Cash Flow Statement Ledger", f"{len(report.cash_flow_entries)} entry/entries")
    cf_headers = [
        ("DATE", CONTENT_W * 0.13, "left"),
        ("TYPE", CONTENT_W * 0.10, "left"),
        ("DESCRIPTION / CATEGORY", CONTENT_W * 0.33, "left"),
        ("REFERENCE", CONTENT_W * 0.16, "left"),
        ("AMOUNT", CONTENT_W * 0.14, "right"),
        ("BALANCE", CONTENT_W * 0.14, "right"),
    ]
    cf_rows = [
        [
            (e.date, None),
            ("CASH IN" if e.direction == "in" else "CASH OUT", EMERALD if e.direction == "in" else CRIMSON),
            (_clip(f"{e.title} ({e.category})", 40), None),
            (_clip(e.reference or "—", 18), None),
            (
                f"{'+' if e.direction == 'in' else '-'}{_money(e.amount_minor, cur)}",
                EMERALD if e.direction == "in" else CRIMSON,
            ),
            (
                _money(e.running_balance_minor, cur),
                EMERALD if e.running_balance_minor >= 0 else CRIMSON,
            ),
        ]
        for e in report.cash_flow_entries
    ]
    draw_table(cf_headers, cf_rows, "No cash flow entries recorded in this reporting window.")

    # ── 5. Client Invoices Summary ─────────────────────────────────────────
    draw_section_heading("5. Client Invoices", f"{len(report.invoices)} invoice(s)")
    inv_headers = [
        ("INVOICE #", CONTENT_W * 0.15, "left"),
        ("PROJECT / CLIENT", CONTENT_W * 0.31, "left"),
        ("STATUS", CONTENT_W * 0.13, "left"),
        ("TOTAL", CONTENT_W * 0.13, "right"),
        ("PAID", CONTENT_W * 0.14, "right"),
        ("BALANCE DUE", CONTENT_W * 0.14, "right"),
    ]
    inv_rows = [
        [
            (inv.number, None),
            (_clip(f"{inv.project_title} — {inv.client_name}", 36), None),
            (
                inv.settlement.upper() if inv.status == "issued" else inv.status.upper(),
                EMERALD if inv.settlement == "paid" else (CRIMSON if inv.settlement == "overdue" else AMBER),
            ),
            (_money(inv.total_minor, inv.currency or cur), None),
            (_money(inv.paid_minor, inv.currency or cur), EMERALD if inv.paid_minor > 0 else MUTED),
            (
                _money(inv.balance_due_minor, inv.currency or cur),
                AMBER if inv.balance_due_minor > 0 else MUTED,
            ),
        ]
        for inv in report.invoices
    ]
    draw_table(inv_headers, inv_rows, "No client invoices found.")

    # ── 6. Project Pipeline ────────────────────────────────────────────────
    draw_section_heading("6. Project Pipeline", f"{len(report.projects)} project(s)")
    proj_headers = [
        ("PROJECT", CONTENT_W * 0.28, "left"),
        ("CLIENT", CONTENT_W * 0.22, "left"),
        ("STAGE", CONTENT_W * 0.16, "left"),
        ("PROGRESS", CONTENT_W * 0.10, "right"),
        ("SHOOT DATE", CONTENT_W * 0.12, "right"),
        ("DEADLINE", CONTENT_W * 0.12, "right"),
    ]
    proj_rows = [
        [
            (_clip(p.title, 30), None),
            (_clip(p.client_name, 22), None),
            (p.stage.replace("_", " ").title(), None),
            (f"{p.progress_percent}%", EMERALD if p.progress_percent == 100 else INK),
            (p.event_date or "TBD", None),
            (p.deadline or "—", CRIMSON if p.is_due else MUTED),
        ]
        for p in report.projects
    ]
    draw_table(proj_headers, proj_rows, "No projects recorded in this reporting window.")

    # ── 7. Studio Expenses Ledger ──────────────────────────────────────────
    draw_section_heading("7. Studio Expenses", f"{len(report.expenses)} expense(s)")
    exp_headers = [
        ("DATE", CONTENT_W * 0.16, "left"),
        ("CATEGORY", CONTENT_W * 0.20, "left"),
        ("DESCRIPTION", CONTENT_W * 0.46, "left"),
        ("AMOUNT", CONTENT_W * 0.18, "right"),
    ]
    exp_rows = [
        [
            (e.expense_date.strftime("%-d %b %Y"), None),
            (_clip(e.category, 20), None),
            (_clip(e.description, 52), None),
            (f"-{_money(e.amount_minor, e.currency or cur)}", CRIMSON),
        ]
        for e in report.expenses
    ]
    draw_table(exp_headers, exp_rows, "No studio expenses logged in this reporting window.")

    draw_footer()
    c.save()
    return buf.getvalue()


def render_creator_report_csv(report: Any, *, studio_name: str) -> bytes:
    """Render a full multi-section Creator Studio Report CSV (UTF-8 with BOM for Excel)."""
    cur = report.currency or "GBP"
    out = StringIO()
    w = csv.writer(out)

    w.writerow(["CABMORA FLOW — CREATOR STUDIO REPORT"])
    w.writerow(["Studio", studio_name])
    w.writerow(["Reporting Period", report.period_label])
    w.writerow(["Date Range", f"{report.start_date} to {report.end_date}"])
    w.writerow(["Currency", cur])
    w.writerow(["Generated At (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")])
    w.writerow([])

    w.writerow(["=== EXECUTIVE SUMMARY ==="])
    w.writerow(["Metric", "Value"])
    w.writerow(["Cash In (Total Income)", f"{report.total_income_minor / 100:.2f}"])
    w.writerow(["Cash Out (Total Expenses)", f"{report.total_expenses_minor / 100:.2f}"])
    w.writerow(["Net Cash Flow", f"{report.net_profit_minor / 100:.2f}"])
    w.writerow(["Receivables (Unpaid Invoices)", f"{report.outstanding_minor / 100:.2f}"])
    w.writerow(["Clients Booked", report.clients_booked])
    w.writerow(["Projects Worked On", report.projects_worked_on])
    w.writerow(["Completed Projects", report.completed_projects])
    w.writerow(["Upcoming Projects", report.upcoming_projects])
    w.writerow(["Projects Due (Next 7 Days)", report.projects_due])
    w.writerow(["Overall Project Progress (%)", report.overall_progress_percent])
    w.writerow([])

    w.writerow(["=== CASH FLOW STATEMENT ==="])
    w.writerow(["Date", "Direction", "Category", "Description", "Reference", "Amount", "Running Balance"])
    for e in report.cash_flow_entries:
        signed_amt = e.amount_minor / 100 if e.direction == "in" else -(e.amount_minor / 100)
        w.writerow([
            e.date,
            "Cash In" if e.direction == "in" else "Cash Out",
            e.category,
            e.title,
            e.reference,
            f"{signed_amt:.2f}",
            f"{e.running_balance_minor / 100:.2f}",
        ])
    w.writerow([])

    w.writerow(["=== CLIENT INVOICES ==="])
    w.writerow(["Invoice Number", "Project", "Client", "Status", "Settlement", "Total", "Paid", "Balance Due", "Currency", "Due Date", "Created"])
    for inv in report.invoices:
        w.writerow([
            inv.number,
            inv.project_title,
            inv.client_name,
            inv.status,
            inv.settlement,
            f"{inv.total_minor / 100:.2f}",
            f"{inv.paid_minor / 100:.2f}",
            f"{inv.balance_due_minor / 100:.2f}",
            inv.currency,
            inv.due_at or "",
            inv.created_at,
        ])
    w.writerow([])

    w.writerow(["=== STUDIO EXPENSES ==="])
    w.writerow(["Date", "Category", "Description", "Amount", "Currency"])
    for exp in report.expenses:
        w.writerow([
            exp.expense_date.strftime("%Y-%m-%d"),
            exp.category,
            exp.description,
            f"{exp.amount_minor / 100:.2f}",
            exp.currency,
        ])
    w.writerow([])

    w.writerow(["=== PROJECTS ==="])
    w.writerow(["Project", "Client", "Event Type", "Stage", "Progress (%)", "Event Date", "Deadline", "Due Soon"])
    for p in report.projects:
        w.writerow([
            p.title,
            p.client_name,
            p.event_type,
            p.stage,
            p.progress_percent,
            p.event_date or "",
            p.deadline or "",
            "Yes" if p.is_due else "No",
        ])

    return ("\ufeff" + out.getvalue()).encode("utf-8")
