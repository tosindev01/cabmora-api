"""Luxury editorial invoice PDF renderer powered by ReportLab + Pillow.

Draws a bespoke studio-branded invoice featuring:
- Deep forest/noir masthead banner with warm gold accent rule
- Creator's uploaded studio logo (or a gold-rimmed monogram crest fallback)
- Creator studio details (name, specialization tagline, address, email, phone, tax/VAT)
- Client & project details cards
- Clean zebra-striped itemized table with automatic multi-page continuation
- Highlighted totals card and payment instructions / notes footer
"""

from datetime import datetime, timezone
from io import BytesIO

from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdfcanvas

from app.core.display import DISPLAY_TZ
from app.domain.entities.invoice import Invoice, InvoiceStatus, Settlement
from app.domain.services.invoice_renderer import (
    BankTransferDetails,
    InvoiceRenderer,
    IssuerIdentity,
    RenderedDocument,
)

# Brand editorial palette
FOREST = colors.Color(0.043, 0.122, 0.102)       # #0B1F1A deep studio forest
FOREST_SOFT = colors.Color(0.082, 0.192, 0.161)  # #153129
GOLD = colors.Color(0.788, 0.659, 0.416)         # #C9A86A warm studio gold
GOLD_PALE = colors.Color(0.976, 0.961, 0.929)    # #F9F5ED soft cream accent
CANVAS = colors.Color(0.984, 0.976, 0.961)       # #FBF9F5 warm ivory card fill
INK = colors.Color(0.082, 0.075, 0.063)          # #151310 rich charcoal
MUTED = colors.Color(0.42, 0.40, 0.37)
RULE = colors.Color(0.88, 0.86, 0.82)
EMERALD = colors.Color(0.078, 0.478, 0.306)
AMBER = colors.Color(0.68, 0.39, 0.08)
CRIMSON = colors.Color(0.72, 0.16, 0.16)

PAGE_W, PAGE_H = A4
MARGIN = 18 * mm
CONTENT_W = PAGE_W - 2 * MARGIN
FLOOR = MARGIN + 68
TOTALS_HEIGHT = 96

_SYMBOLS = {"GBP": "£", "USD": "$", "EUR": "€", "NGN": "NGN ", "CAD": "CA$", "AUD": "A$"}

_STATE_META = {
    Settlement.PAID: ("PAID IN FULL", EMERALD),
    Settlement.PART_PAID: ("PART PAID", AMBER),
    Settlement.OVERDUE: ("OVERDUE", CRIMSON),
    Settlement.UNPAID: ("UNPAID", GOLD),
}


def money(minor: int, currency: str) -> str:
    cur = (currency or "GBP").upper()
    symbol = _SYMBOLS.get(cur)
    body = f"{minor / 100:,.2f}"
    return f"{symbol}{body}" if symbol else f"{cur} {body}"


def _date(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return f"{value.astimezone(DISPLAY_TZ):%-d %B %Y}"


def _initials(name: str) -> str:
    parts = [p for p in (name or "CM").strip().split() if p]
    if not parts:
        return "CM"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f"{parts[0][0]}{parts[1][0]}".upper()


def _prepare_logo_reader(logo_bytes: bytes | None) -> ImageReader | None:
    if not logo_bytes:
        return None
    try:
        with Image.open(BytesIO(logo_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            img = ImageOps.fit(img.convert("RGBA"), (240, 240), method=Image.Resampling.LANCZOS)
            bg = Image.new("RGB", (240, 240), (255, 255, 255))
            bg.paste(img, mask=img.split()[3])
            out = BytesIO()
            bg.save(out, format="PNG")
            out.seek(0)
            return ImageReader(out)
    except Exception:
        return None


def _wrap_text(text: str, max_chars: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        candidate = f"{cur} {w}".strip() if cur else w
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            cur = w[:max_chars]
    if cur:
        lines.append(cur)
    return lines


class ReportLabInvoiceRenderer(InvoiceRenderer):
    def render(
        self,
        invoice: Invoice,
        *,
        issuer: IssuerIdentity,
        bill_to: str,
        project_title: str,
        bank: BankTransferDetails | None = None,
        bill_to_email: str | None = None,
        bill_to_phone: str | None = None,
        project_location: str | None = None,
        project_date: str | None = None,
    ) -> RenderedDocument:
        buffer = BytesIO()
        c = pdfcanvas.Canvas(buffer, pagesize=A4)
        c.setTitle(f"Invoice {invoice.number or 'Draft'} — {issuer.name}")
        c.setAuthor(issuer.name)

        y = self._header(c, invoice, issuer)
        y = self._parties_and_meta(
            c,
            y,
            invoice,
            issuer,
            bill_to=bill_to,
            bill_to_email=bill_to_email,
            bill_to_phone=bill_to_phone,
            project_title=project_title,
            project_location=project_location,
            project_date=project_date,
        )
        y = self._lines(c, y, invoice)
        y = self._totals(c, y, invoice, issuer)
        y = self._notes_and_payment(c, y, invoice, bank)
        self._footer(c, invoice, issuer)

        c.showPage()
        c.save()
        return RenderedDocument(
            data=buffer.getvalue(),
            content_type="application/pdf",
            filename=f"Invoice-{invoice.number or 'draft'}.pdf",
        )

    # ── Luxury Masthead Header ───────────────────────────────────────────────

    def _header(self, c, invoice: Invoice, issuer: IssuerIdentity) -> float:
        banner_h = 40 * mm
        banner_y = PAGE_H - banner_h

        # Full-bleed deep forest header banner
        c.setFillColor(FOREST)
        c.rect(0, banner_y, PAGE_W, banner_h, stroke=0, fill=1)

        # Warm gold accent bar beneath banner
        c.setFillColor(GOLD)
        c.rect(0, banner_y - 2.2, PAGE_W, 2.2, stroke=0, fill=1)

        # Left side: Creator Logo or bespoke gold monogram crest
        logo_size = 18 * mm
        logo_x = MARGIN
        logo_y = banner_y + (banner_h - logo_size) / 2

        logo_reader = _prepare_logo_reader(issuer.logo_bytes)
        if logo_reader is not None:
            c.setStrokeColor(GOLD)
            c.setLineWidth(1.2)
            c.roundRect(logo_x - 1, logo_y - 1, logo_size + 2, logo_size + 2, 4, stroke=1, fill=0)
            c.drawImage(
                logo_reader,
                logo_x,
                logo_y,
                width=logo_size,
                height=logo_size,
                preserveAspectRatio=True,
                mask="auto",
            )
        else:
            cx = logo_x + logo_size / 2
            cy = logo_y + logo_size / 2
            c.setFillColor(FOREST_SOFT)
            c.setStrokeColor(GOLD)
            c.setLineWidth(1.5)
            c.circle(cx, cy, logo_size / 2, stroke=1, fill=1)
            c.setFillColor(GOLD)
            c.setFont("Times-Bold", 16)
            c.drawCentredString(cx, cy - 5.5, _initials(issuer.name))

        text_x = logo_x + logo_size + 5.5 * mm
        c.setFillColor(colors.white)
        c.setFont("Times-Bold", 18)
        c.drawString(text_x, banner_y + banner_h - 15.5 * mm, issuer.name[:34])

        tagline = (issuer.tagline or "Photography & Cinematography Studio").strip()
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 7.5)
        c.drawString(text_x, banner_y + banner_h - 21.5 * mm, tagline[:50].upper())

        contact_line = "  ·  ".join(p for p in (issuer.email, issuer.phone) if p)
        if contact_line:
            c.setFillColor(colors.Color(0.84, 0.85, 0.83))
            c.setFont("Helvetica", 8)
            c.drawString(text_x, banner_y + banner_h - 27.5 * mm, contact_line[:60])

        # Right side: INVOICE title, number & status badge
        right_x = PAGE_W - MARGIN
        c.setFillColor(colors.white)
        c.setFont("Times-Bold", 24)
        c.drawRightString(right_x, banner_y + banner_h - 15 * mm, "INVOICE")

        inv_label = invoice.number or "DRAFT PREVIEW"
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 10)
        c.drawRightString(right_x, banner_y + banner_h - 21.5 * mm, inv_label)

        # Status badge pill
        if invoice.status is InvoiceStatus.DRAFT:
            badge_text, badge_color = "DRAFT", AMBER
        elif invoice.status is InvoiceStatus.VOID:
            badge_text, badge_color = "VOID", CRIMSON
        else:
            badge_text, badge_color = _STATE_META.get(invoice.settlement, ("ISSUED", GOLD))

        pill_w = max(24 * mm, len(badge_text) * 2.1 * mm + 8 * mm)
        pill_h = 5.5 * mm
        pill_x = right_x - pill_w
        pill_y = banner_y + 7.5 * mm
        c.setFillColor(badge_color)
        c.roundRect(pill_x, pill_y, pill_w, pill_h, 2.5 * mm, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 7)
        c.drawCentredString(pill_x + pill_w / 2, pill_y + 1.8 * mm, badge_text)

        return banner_y - 12 * mm

    # ── Parties & Project Metadata Cards ────────────────────────────────────

    def _parties_and_meta(
        self,
        c,
        y: float,
        invoice: Invoice,
        issuer: IssuerIdentity,
        *,
        bill_to: str,
        bill_to_email: str | None,
        bill_to_phone: str | None,
        project_title: str,
        project_location: str | None,
        project_date: str | None,
    ) -> float:
        card_h = 34 * mm
        card_y = y - card_h

        # Soft ivory backdrop card spanning full content width
        c.setFillColor(CANVAS)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.7)
        c.roundRect(MARGIN, card_y, CONTENT_W, card_h, 3 * mm, stroke=1, fill=1)

        col1_x = MARGIN + 5 * mm
        col2_x = MARGIN + CONTENT_W * 0.36
        col3_x = MARGIN + CONTENT_W * 0.69

        # Subtle vertical dividers
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(col2_x - 3 * mm, card_y + 4 * mm, col2_x - 3 * mm, y - 4 * mm)
        c.line(col3_x - 3 * mm, card_y + 4 * mm, col3_x - 3 * mm, y - 4 * mm)

        top = y - 6.5 * mm

        # Column 1: FROM (Creator Studio)
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 7)
        c.drawString(col1_x, top, "FROM")
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(col1_x, top - 12, issuer.name[:28])
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        ly = top - 23
        for part in [p.strip() for p in (issuer.address or "").split(",") if p.strip()][:2]:
            c.drawString(col1_x, ly, part[:32])
            ly -= 10
        if issuer.email:
            c.drawString(col1_x, ly, issuer.email[:32])
            ly -= 10
        if issuer.phone:
            c.drawString(col1_x, ly, issuer.phone[:32])
            ly -= 10
        if issuer.vat_number:
            c.drawString(col1_x, ly, f"Tax / VAT: {issuer.vat_number}"[:32])

        # Column 2: BILL TO (Client)
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 7)
        c.drawString(col2_x, top, "BILL TO")
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(col2_x, top - 12, (bill_to or "Client")[:28])
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        ry = top - 23
        if bill_to_email:
            c.drawString(col2_x, ry, bill_to_email[:32])
            ry -= 10
        if bill_to_phone:
            c.drawString(col2_x, ry, bill_to_phone[:32])
            ry -= 10
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(col2_x, ry - 2, f"Project: {project_title[:24]}")
        if project_location:
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 7.5)
            c.drawString(col2_x, ry - 12, project_location[:32])

        # Column 3: INVOICE SUMMARY DATES
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 7)
        c.drawString(col3_x, top, "INVOICE DETAILS")
        meta_rows = [
            ("Issued:", _date(invoice.issued_at) if invoice.issued_at else "Draft (Not issued)"),
            ("Due Date:", _date(invoice.due_at)),
            ("Currency:", (invoice.currency or "GBP").upper()),
        ]
        if project_date:
            meta_rows.append(("Event Date:", project_date))
        my = top - 13
        for k, v in meta_rows:
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 8)
            c.drawString(col3_x, my, k)
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 8)
            c.drawRightString(MARGIN + CONTENT_W - 4 * mm, my, v[:20])
            my -= 12

        return card_y - 10 * mm

    # ── Itemized Table ───────────────────────────────────────────────────────

    def _lines(self, c, y: float, invoice: Invoice) -> float:
        qty_x = PAGE_W - MARGIN - 66 * mm
        unit_x = PAGE_W - MARGIN - 36 * mm
        amount_x = PAGE_W - MARGIN - 4 * mm

        y = self._columns(c, y)

        for idx, item in enumerate(invoice.line_items):
            desc_lines = _wrap_text(item.description, 52) or ["Photography / Video Services"]
            row_h = max(10 * mm, (len(desc_lines) * 4.5 + 5.5) * mm)
            if y - row_h < FLOOR:
                y = self._continue(c, invoice)

            row_bottom = y - row_h
            if idx % 2 == 1:
                c.setFillColor(GOLD_PALE)
                c.rect(MARGIN, row_bottom, CONTENT_W, row_h, stroke=0, fill=1)

            text_y = y - 6.2 * mm
            c.setFillColor(INK)
            c.setFont("Helvetica", 9.5)
            for dl in desc_lines:
                c.drawString(MARGIN + 4 * mm, text_y, dl)
                text_y -= 4.5 * mm

            first_y = y - 6.2 * mm
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 9.5)
            c.drawRightString(qty_x, first_y, str(item.quantity))
            c.drawRightString(unit_x, first_y, money(item.unit_amount_minor, invoice.currency))
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 9.5)
            c.drawRightString(amount_x, first_y, money(item.amount_minor, invoice.currency))

            c.setStrokeColor(RULE)
            c.setLineWidth(0.5)
            c.line(MARGIN, row_bottom, MARGIN + CONTENT_W, row_bottom)
            y = row_bottom

        return y - 8 * mm

    def _continue(self, c, invoice: Invoice) -> float:
        c.showPage()
        y = PAGE_H - MARGIN
        c.setFillColor(FOREST)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(MARGIN, y, f"Invoice {invoice.number or 'Draft'} — continued")
        c.setStrokeColor(GOLD)
        c.setLineWidth(1.0)
        c.line(MARGIN, y - 4 * mm, MARGIN + CONTENT_W, y - 4 * mm)
        return self._columns(c, y - 10 * mm)

    @staticmethod
    def _columns(c, y: float) -> float:
        bar_h = 8.5 * mm
        bar_y = y - bar_h
        qty_x = PAGE_W - MARGIN - 66 * mm
        unit_x = PAGE_W - MARGIN - 36 * mm
        amount_x = PAGE_W - MARGIN - 4 * mm

        c.setFillColor(FOREST)
        c.roundRect(MARGIN, bar_y, CONTENT_W, bar_h, 1.8 * mm, stroke=0, fill=1)

        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 7.5)
        ty = bar_y + 3 * mm
        c.drawString(MARGIN + 4 * mm, ty, "DESCRIPTION")
        c.drawRightString(qty_x, ty, "QTY")
        c.drawRightString(unit_x, ty, "UNIT PRICE")
        c.drawRightString(amount_x, ty, "AMOUNT")
        return bar_y

    # ── Totals Summary Box ──────────────────────────────────────────────────

    def _totals(self, c, y: float, invoice: Invoice, issuer: IssuerIdentity) -> float:
        if y - TOTALS_HEIGHT < FLOOR:
            y = self._continue(c, invoice) - 6 * mm

        box_w = 78 * mm
        box_x = PAGE_W - MARGIN - box_w
        rows: list[tuple[str, str, bool, colors.Color]] = [
            ("Subtotal", money(invoice.total_minor, invoice.currency), False, INK),
        ]
        if invoice.paid_minor:
            rows.append(("Amount Paid", f"-{money(invoice.paid_minor, invoice.currency)}", False, EMERALD))

        row_y = y - 4 * mm
        for label, value, _, col in rows:
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 9.5)
            c.drawString(box_x + 4 * mm, row_y, label)
            c.setFillColor(col)
            c.setFont("Helvetica-Bold", 9.5)
            c.drawRightString(PAGE_W - MARGIN - 4 * mm, row_y, value)
            row_y -= 6.5 * mm

        # Highlighted Balance Due bar
        due_h = 11 * mm
        due_y = row_y - due_h + 2 * mm
        c.setFillColor(FOREST)
        c.roundRect(box_x, due_y, box_w, due_h, 2 * mm, stroke=0, fill=1)
        c.setFillColor(GOLD)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(box_x + 4 * mm, due_y + 3.8 * mm, "BALANCE DUE")
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 12)
        c.drawRightString(
            PAGE_W - MARGIN - 4 * mm,
            due_y + 3.4 * mm,
            money(invoice.due_minor, invoice.currency),
        )

        after_y = due_y - 5 * mm
        if not issuer.vat_number:
            c.setFillColor(MUTED)
            c.setFont("Helvetica-Oblique", 7.5)
            c.drawRightString(PAGE_W - MARGIN - 2 * mm, after_y, "No VAT charged.")
            after_y -= 5 * mm

        return after_y

    # ── Notes & Payment Instructions ────────────────────────────────────────

    def _notes_and_payment(
        self, c, y: float, invoice: Invoice, bank: BankTransferDetails | None
    ) -> float:
        has_notes = bool(invoice.notes and invoice.notes.strip())
        show_pay = invoice.status is InvoiceStatus.ISSUED and invoice.due_minor > 0
        if not has_notes and not show_pay:
            return y

        y -= 6 * mm
        if y < FLOOR + 35:
            y = self._continue(c, invoice) - 8 * mm

        if show_pay:
            c.setFillColor(GOLD)
            c.setFont("Helvetica-Bold", 7.5)
            c.drawString(MARGIN, y, "PAYMENT INSTRUCTIONS")
            y -= 5.5 * mm
            if bank is None:
                c.setFillColor(INK)
                c.setFont("Helvetica", 9)
                c.drawString(
                    MARGIN,
                    y,
                    "Pay online directly via your Cabmora Client Portal, or contact the studio for bank details.",
                )
                y -= 6 * mm
            else:
                c.setFillColor(INK)
                c.setFont("Helvetica-Bold", 9)
                c.drawString(MARGIN, y, f"Bank Transfer to {bank.account_name}")
                y -= 4.8 * mm
                c.setFillColor(MUTED)
                c.setFont("Helvetica", 8.5)
                c.drawString(
                    MARGIN,
                    y,
                    f"{bank.bank_name}  ·  Sort code {bank.sort_code}  ·  Account {bank.account_number}"
                    + (f"  ·  IBAN {bank.iban}" if bank.iban else ""),
                )
                y -= 4.8 * mm
                if invoice.number:
                    c.setFillColor(INK)
                    c.setFont("Helvetica-Bold", 8.5)
                    c.drawString(MARGIN, y, f"Reference: {invoice.number}")
                    y -= 6 * mm

        if has_notes:
            y -= 2 * mm
            c.setFillColor(GOLD)
            c.setFont("Helvetica-Bold", 7.5)
            c.drawString(MARGIN, y, "NOTES & TERMS")
            y -= 5 * mm
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 8.5)
            for line in _wrap_text(invoice.notes or "", 92)[:4]:
                c.drawString(MARGIN, y, line)
                y -= 4.5 * mm

        return y

    # ── Branded Footer ──────────────────────────────────────────────────────

    def _footer(self, c, invoice: Invoice, issuer: IssuerIdentity) -> None:
        y = MARGIN + 10 * mm
        c.setStrokeColor(RULE)
        c.setLineWidth(0.6)
        c.line(MARGIN, y + 6 * mm, PAGE_W - MARGIN, y + 6 * mm)

        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        c.drawString(MARGIN, y + 1 * mm, f"Thank you for choosing {issuer.name}.")

        right_parts = [issuer.name]
        if issuer.email:
            right_parts.append(issuer.email)
        if issuer.company_number:
            right_parts.append(f"Co. {issuer.company_number}")
        c.drawRightString(PAGE_W - MARGIN, y + 1 * mm, "  ·  ".join(right_parts)[:85])
