"""The customer bill as a PDF (one meter).

Two halves:
  bill_data(db, invoice_id)  -> a plain dict with everything the bill shows,
                                read from the invoice, its billing period, the
                                contract and the account ledger.
  render_bill(data)          -> PDF bytes. Pure: no database, tested directly.

Sections follow the old bill: header (account, bill number, bill date, page),
balance strip (previous balance, new charges, payments/adjustments, amount
due, due date), meter read, current charges (electric service, TDSP
pass-through, taxes), payments and adjustments, contract details, usage
history, and a tear-off payment stub.

Company details come only from the tenant settings (utils.email_routing),
never from code. A detail that is not set is left off the bill.

A draft bill is drawn with the balance block as it would be if posted today
(same rule as posting: account_ledger.bill_figures) and marked DRAFT.
"""
from __future__ import annotations

import io
import os
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger
from controllers import late_fee
from controllers.invoice_engine import get_invoice, _TAX_LINE_LABELS
from utils.email_routing import (
    get_tenant_address,
    get_tenant_display_name,
    get_tenant_legal_name,
    get_tenant_phone,
    get_tenant_puc_license,
    get_tenant_website,
)

ENTRY_LABELS = {
    "payment": "Payment",
    "returned_payment": "Returned payment",
    "adjustment": "Adjustment",
    "transfer": "Transfer",
    "rebill": "Rebill adjustment",
    "late_fee": "Late fee",
}


class BillPdfError(ValueError):
    """Safe to show the user."""


def _m(v) -> Decimal:
    return ledger.money(v)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

async def _contract(db: AsyncSession, esi_id: str, on: Optional[date]) -> dict:
    r = await db.execute(text("""
        SELECT serial, cust_id, company_name, cust_first_name, cust_last_name,
               billing_address, billing_city, billing_state, billing_zip,
               premise_address, premise_address2, premise_city, premise_state, premise_zip,
               contract_rate, contract_start_date, contract_end_date
        FROM contract_renewal
        WHERE premise_id = :esi AND status = 'active'
        ORDER BY (contract_start_date <= :on AND (contract_end_date IS NULL OR contract_end_date >= :on)) DESC,
                 contract_start_date DESC, serial DESC
        LIMIT 1
    """), {"esi": esi_id, "on": on})
    m = r.mappings().first()
    return dict(m) if m else {}


async def _period(db: AsyncSession, bp_id: int) -> dict:
    r = await db.execute(text("""
        SELECT bp.service_start, bp.service_end, bp.billing_days, bp.usage_kwh, bp.kw_demand,
               bp.contract_rate, bp.energy_charge, bp.meter_fee,
               u.meter_number, u.meter_type, u.tdsp_name, u.is_estimated,
               tc.bill_name AS tdsp_bill_name, tc.outage_phone
        FROM billing_periods bp
        LEFT JOIN edi_867_usage u ON u.id = bp.edi_867_id
        LEFT JOIN tdsp_contacts tc ON tc.tdsp_duns = u.tdsp_duns
        WHERE bp.id = :id
    """), {"id": bp_id})
    m = r.mappings().first()
    return dict(m) if m else {}


async def _charges(db: AsyncSession, bp_id: int) -> list[dict]:
    r = await db.execute(text("""
        SELECT charge_source, charge_category, charge_code, description, amount,
               is_taxable, unit_rate, unit, quantity
        FROM billing_period_charges WHERE billing_period_id = :id
        ORDER BY sort_order, id
    """), {"id": bp_id})
    return [dict(m) for m in r.mappings().all()]


async def _usage_history(db: AsyncSession, esi_id: str, upto: Optional[date], n: int = 13) -> list[dict]:
    r = await db.execute(text("""
        SELECT service_end, usage_kwh FROM billing_periods
        WHERE esi_id = :esi AND status <> 'cancelled' AND service_end <= :upto
        ORDER BY service_end DESC LIMIT :n
    """), {"esi": esi_id, "upto": upto, "n": n})
    return [{"service_end": m["service_end"], "usage_kwh": m["usage_kwh"]}
            for m in reversed(r.mappings().all())]


async def bill_data(db: AsyncSession, invoice_id: int) -> dict:
    inv = await get_invoice(invoice_id, db)
    if not inv:
        raise BillPdfError(f"Invoice {invoice_id} not found")
    if inv["status"] == "void":
        raise BillPdfError(f"Invoice {inv['invoice_number']} is void")
    esi = inv["esi_id"]
    inv_date = date.fromisoformat(inv["invoice_date"]) if inv["invoice_date"] else date.today()
    period = await _period(db, inv["billing_period_id"])
    charges = await _charges(db, inv["billing_period_id"])
    contract = await _contract(db, esi, period.get("service_end"))
    rows = await ledger.account_rows(db, esi, inv["account_number"])

    draft = inv["status"] == "draft"
    if draft:
        fig = ledger.bill_figures(rows, inv_date, inv["total_amount"])
        picked = set(fig["picked_ids"])
        lines = [r for r in rows if r["id"] in picked]
        balance = {k: fig[k] for k in ("previous_balance", "payments_total",
                                       "adjustments_total", "current_charges", "amount_due")}
    else:
        lines = [r for r in rows if r.get("billed_invoice_id") == invoice_id
                 and r["entry_type"] not in ledger.NOT_PICKED_UP and r.get("status") == "posted"]
        balance = {
            "previous_balance": _m(inv["previous_balance"]),
            "payments_total": _m(inv["payments_total"]),
            "adjustments_total": _m(inv["adjustments_total"]),
            "current_charges": _m(inv["total_amount"]),
            "amount_due": _m(inv["amount_due"]),
        }

    # Amount due after the due date: same base as the late-fee run (late fees
    # already on the account are never charged a late fee).
    fees_in = sum((ledger.row_total(r) for r in rows if r["entry_type"] == "late_fee"
                   and r.get("status") == "posted"
                   and (r.get("billed_invoice_id") is not None or r in lines)), Decimal("0.00"))
    terms = await late_fee.contract_terms(db, esi, period.get("service_end"))
    fee = late_fee.fee_for(balance["amount_due"] - fees_in, Decimal(str(terms["late_fee_pct"])))

    return {
        "invoice": inv,
        "draft": draft,
        "period": period,
        "charges": charges,
        "contract": contract,
        "balance": balance,
        "lines": [{"posted_date": r.get("posted_date"), "entry_type": r["entry_type"],
                   "description": r.get("description"), "amount": ledger.row_total(r)} for r in lines],
        "late_fee_pct": terms["late_fee_pct"],
        "amount_after_due": balance["amount_due"] + fee,
        "usage_history": await _usage_history(db, esi, period.get("service_end")),
        "company": company_details(),
    }


def company_details() -> dict:
    return {
        "brand": get_tenant_display_name(),
        "legal_name": get_tenant_legal_name(),
        "address": get_tenant_address(),
        "phone": get_tenant_phone(),
        "website": get_tenant_website(),
        "puc_license": get_tenant_puc_license(),
        # The notice block. The two regulatory texts default to the wording
        # on the old Texas bills; a setting replaces them. Blank optional
        # lines are left off.
        "disconnect_notice": _setting("TENANT_BILL_DISCONNECT_NOTICE", DEFAULT_DISCONNECT_NOTICE),
        "complaint_notice": _setting("TENANT_BILL_COMPLAINT_NOTICE", DEFAULT_COMPLAINT_NOTICE),
        "donation_note": os.getenv("TENANT_BILL_DONATION_NOTE", "").strip(),
        "bill_notice": os.getenv("TENANT_BILL_NOTICE", "").strip(),
    }


DEFAULT_DISCONNECT_NOTICE = (
    "Failure to pay your electric bill on time may result in disconnection of "
    "service and a deposit may be required.")
DEFAULT_COMPLAINT_NOTICE = (
    "If you believe that this bill is incorrect or includes unauthorized charges, "
    "please contact us. If we fail to resolve the problem to your satisfaction, you "
    "may file a complaint with the Public Utility Commission, P.O. Box 13326, Austin, "
    "TX 78711-3326 or call them at (888)782-8477. Hearing and speech impaired "
    "individuals with text telephones, contact the Commission at (512)936-7136.")


def _setting(name: str, default: str) -> str:
    v = os.getenv(name)
    return default if v is None else v.strip()


def notice_lines(data: dict) -> list[str]:
    """The ruled notice block, top to bottom. Pure."""
    p, co = data["period"], data["company"]
    out = []
    name = p.get("tdsp_bill_name") or p.get("tdsp_name")
    if name:
        phone = p.get("outage_phone")
        out.append(f"For Outages / Emergencies Call: {name}" + (f" {phone}" if phone else ""))
    for x in (co.get("disconnect_notice"), co.get("complaint_notice"),
              co.get("website") and f"Manage your account at {co['website']}",
              co.get("donation_note"), co.get("bill_notice")):
        if x:
            out.append(x)
    return out


# ---------------------------------------------------------------------------
# Render (pure)
# ---------------------------------------------------------------------------

def _d(v) -> str:
    if not v:
        return ""
    if isinstance(v, str):
        s = v.strip()
        try:
            v = date.fromisoformat(s[:10])
        except ValueError:
            # contract_end_date is stored as MM/DD/YYYY text
            v = datetime.strptime(s, "%m/%d/%Y").date()
    return v.strftime("%m/%d/%y")


def _usd(v) -> str:
    v = _m(v)
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _num(v, places=0) -> str:
    if v is None:
        return ""
    return f"{Decimal(str(v)):,.{places}f}"


def _customer_name(c: dict) -> str:
    if c.get("company_name"):
        return str(c["company_name"])
    return " ".join(x for x in (c.get("cust_first_name"), c.get("cust_last_name")) if x)


def _addr(c: dict, kind: str) -> list[str]:
    if kind == "billing":
        l1 = c.get("billing_address")
        l2 = ", ".join(x for x in (c.get("billing_city"), c.get("billing_state")) if x)
        zp = c.get("billing_zip")
    else:
        l1 = " ".join(x for x in (c.get("premise_address"), c.get("premise_address2")) if x)
        l2 = ", ".join(x for x in (c.get("premise_city"), c.get("premise_state")) if x)
        zp = c.get("premise_zip")
    return [x for x in (l1, f"{l2} {zp or ''}".strip()) if x]


def charge_sections(data: dict) -> dict:
    """Group the bill's charges the way the bill prints them. Pure."""
    p, ch = data["period"], data["charges"]
    electric: list[tuple[str, Decimal]] = []
    energy_rows = [c for c in ch if c["charge_source"] == "supplier" and c["charge_category"] == "energy"]
    if energy_rows:
        for c in energy_rows:
            electric.append((c.get("description") or "Energy charge", _m(c["amount"])))
    elif p.get("energy_charge") is not None:
        rate = p.get("contract_rate")
        label = "Energy charge"
        if p.get("usage_kwh") is not None and rate is not None:
            label = f"Energy charge {_num(p['usage_kwh'])} kWh @ ${Decimal(str(rate)):.5f} per kWh"
        electric.append((label, _m(p["energy_charge"])))
    fee_rows = [c for c in ch if c["charge_source"] == "supplier" and c["charge_category"] == "meter_fee"]
    if fee_rows:
        for c in fee_rows:
            electric.append((c.get("description") or "Monthly charge", _m(c["amount"])))
    elif p.get("meter_fee"):
        electric.append(("Monthly charge", _m(p["meter_fee"])))
    for c in ch:
        if c["charge_source"] == "supplier" and c["charge_category"] == "addon":
            electric.append((c.get("description") or c.get("charge_code") or "Other charge", _m(c["amount"])))
    tdsp_tax = sum((_m(c["amount"]) for c in ch if c["charge_source"] == "tdsp" and c["is_taxable"]), Decimal("0.00"))
    tdsp_non = sum((_m(c["amount"]) for c in ch if c["charge_source"] == "tdsp" and not c["is_taxable"]), Decimal("0.00"))
    tdsp = []
    if tdsp_tax:
        tdsp.append(("TDSP pass-through charges - taxable", tdsp_tax))
    if tdsp_non:
        tdsp.append(("TDSP pass-through charges - non-taxable", tdsp_non))
    taxes = [(_TAX_LINE_LABELS.get(c.get("charge_code"), c.get("description") or c.get("charge_code")), _m(c["amount"]))
             for c in ch if c["charge_source"] == "tax"]
    return {"electric": electric, "tdsp": tdsp, "taxes": taxes}


def _usage_chart(hist: list[dict], width: float):
    """Bar chart of kWh per period (month label = period end), as on the old bills."""
    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors
    vals = [float(h["usage_kwh"] or 0) for h in hist]
    d = Drawing(width, 72)
    ch = VerticalBarChart()
    ch.x, ch.y, ch.width, ch.height = 34, 12, width - 44, 56
    ch.data = [vals]
    ch.bars[0].fillColor = colors.HexColor("#777777")
    ch.bars[0].strokeColor = None
    ch.valueAxis.valueMin = 0
    ch.valueAxis.labels.fontSize = 6
    ch.valueAxis.labelTextFormat = lambda v: f"{v:,.0f}"
    ch.categoryAxis.categoryNames = [
        (date.fromisoformat(h["service_end"][:10]) if isinstance(h["service_end"], str) else h["service_end"]).strftime("%b")
        if h["service_end"] else "" for h in hist]
    ch.categoryAxis.labels.fontSize = 6
    d.add(ch)
    return d


def _styles() -> dict:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    norm = ParagraphStyle("n", fontName="Helvetica", fontSize=8.5, leading=11)
    return {
        "W": 7.5 * inch, "inch": inch,
        "small": ParagraphStyle("s", fontName="Helvetica", fontSize=7.5, leading=9.5),
        "tiny": ParagraphStyle("t", fontName="Helvetica", fontSize=6.5, leading=8),
        "norm": norm,
        "bold": ParagraphStyle("b", parent=norm, fontName="Helvetica-Bold"),
        "head": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=9.5, leading=12, spaceBefore=6, spaceAfter=2),
        "brand": ParagraphStyle("br", fontName="Helvetica-Bold", fontSize=16, leading=19),
        "big": ParagraphStyle("o", parent=norm, fontSize=9.5, leading=12),
        "grid": colors.HexColor("#999999"),
        "shade": colors.HexColor("#EEEEEE"),
    }


def _money_table(S, rows, total_label=None, total=None):
    from reportlab.platypus import Paragraph, Table, TableStyle
    W, inch = S["W"], S["inch"]
    t = [[Paragraph(lbl, S["norm"]), _usd(amt)] for lbl, amt in rows]
    if total_label is not None:
        t.append([Paragraph(total_label, S["bold"]), _usd(total)])
    tbl = Table(t, colWidths=[W - 1.3 * inch, 1.3 * inch])
    st = [("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
          ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]
    if total_label is not None:
        st += [("LINEABOVE", (0, -1), (-1, -1), 0.5, S["grid"]), ("FONTNAME", (1, -1), (1, -1), "Helvetica-Bold")]
    tbl.setStyle(TableStyle(st))
    return tbl


def _header(S, co, right_lines: list[str], draft: bool, cust: dict, service: bool = True) -> list:
    """Company block + bill ids, then the customer's billing (and service) address."""
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    W, small, norm = S["W"], S["small"], S["norm"]
    left = [Paragraph(co["brand"], S["brand"])]
    if co["legal_name"] and co["legal_name"] != co["brand"]:
        left.append(Paragraph(co["legal_name"], small))
    for x in (co["address"], co["phone"] and f"Questions: {co['phone']}", co["website"],
              co["puc_license"] and f"PUC License # {co['puc_license']}"):
        if x:
            left.append(Paragraph(x, small))
    right = [Paragraph(x, norm) for x in right_lines]
    if draft:
        right.insert(0, Paragraph('<font color="#CC0000"><b>DRAFT - NOT A BILL</b></font>', norm))
    hdr = Table([[left, right]], colWidths=[W * 0.55, W * 0.45])
    hdr.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    cl = [Paragraph(f"<b>{_customer_name(cust)}</b>", norm)] + [Paragraph(x, norm) for x in _addr(cust, "billing")]
    sv = ([Paragraph("<b>Service address</b>", norm)] + [Paragraph(x, norm) for x in _addr(cust, "premise")]) \
        if service else ""
    ct = Table([[cl, sv]], colWidths=[W / 2, W / 2])
    ct.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return [hdr, Spacer(1, 6), ct, Spacer(1, 6)]


def _strip(S, bal: dict, due_date) -> object:
    from reportlab.platypus import Table, TableStyle
    W, grid = S["W"], S["grid"]
    strip = Table([["Previous Balance", "New Charges", "Payments/Adj.", "Amount Due", "Due Date"],
                   [_usd(bal["previous_balance"]), _usd(bal["current_charges"]),
                    _usd(bal["adjustments_total"] - bal["payments_total"]),
                    _usd(bal["amount_due"]), _d(due_date)]],
                  colWidths=[W / 5] * 5)
    strip.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, grid), ("BACKGROUND", (0, 0), (-1, 0), S["shade"]),
                               ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                               ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold")]))
    return strip


def _notices_table(S, data: dict, width: float):
    from reportlab.platypus import Paragraph, Table, TableStyle
    notes = notice_lines(data)
    if not notes:
        return ""
    nt = Table([[Paragraph(x, S["big"] if i == 0 and x.startswith("For Outages") else S["small"])]
                for i, x in enumerate(notes)], colWidths=[width])
    nt.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, -1), 0.5, S["grid"]),
                            ("LINEBELOW", (0, -1), (-1, -1), 0.5, S["grid"]),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return nt


def _stub(S, co, acct, bill_no, bill_date, name, amount_due, due_date, amount_after) -> list:
    from reportlab.platypus import HRFlowable, Paragraph, Spacer, Table, TableStyle
    W, small, norm = S["W"], S["small"], S["norm"]
    out = [Spacer(1, 4), HRFlowable(width="100%", dash=(3, 3), color=S["grid"]),
           Paragraph("Please return this portion with your payment", small), Spacer(1, 4)]
    after = f"Amount Due After {_d(due_date)}" if due_date else "Amount Due After Due Date"
    stub_l = [Paragraph(f"Acct #: {acct or ''}", norm),
              Paragraph(f"Bill #: {bill_no}   Bill Date: {_d(bill_date)}", norm),
              Paragraph(f"<b>{name}</b>", norm)]
    stub_r = [Paragraph(f"<b>Amount Due: {_usd(amount_due)}</b>   Due by: {_d(due_date)}", norm)]
    if amount_after != amount_due:
        stub_r.append(Paragraph(f"{after}: {_usd(amount_after)}", norm))
    stub_r += [Paragraph("Amount Enclosed: $__________", norm),
               Paragraph(f"Make check payable to: {co['legal_name']}", norm)]
    if co["address"]:
        stub_r.append(Paragraph(co["address"], small))
    stub = Table([[stub_l, stub_r]], colWidths=[W / 2, W / 2])
    stub.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    out.append(stub)
    return out


def _build(story: list, bill_no: str, draft: bool, brand: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(8 * inch, 0.35 * inch, f"Bill # {bill_no}   Page {doc.page}")
        if draft:
            canvas.saveState()
            canvas.setFont("Helvetica-Bold", 60)
            canvas.setFillColor(colors.Color(0.85, 0.85, 0.85, alpha=0.4))
            canvas.translate(4.25 * inch, 5.5 * inch)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, "DRAFT")
            canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                            topMargin=0.5 * inch, bottomMargin=0.6 * inch,
                            title=f"Bill {bill_no}", author=brand)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def bill_story(data: dict, S: Optional[dict] = None, stub: bool = True) -> list:
    """One meter's bill as flowables. In a master bill the meter pages carry
    no payment stub (the old master bills had one stub, on the summary)."""
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    S = S or _styles()
    inv, p, c, bal, co = data["invoice"], data["period"], data["contract"], data["balance"], data["company"]
    sec = charge_sections(data)
    W, inch, small, norm, bold, head = S["W"], S["inch"], S["small"], S["norm"], S["bold"], S["head"]
    grid, shade = S["grid"], S["shade"]

    def money_table(rows, total_label=None, total=None):
        return _money_table(S, rows, total_label, total)

    story = _header(S, co, [f"Acct #: {inv.get('account_number') or ''}", f"Bill #: {inv['invoice_number']}",
                            f"Bill Date: {_d(inv['invoice_date'])}", f"Service at ESI ID: {inv['esi_id']}"],
                    data["draft"], c)

    # Balance strip
    story.append(Paragraph(f"Bill Period {_d(p.get('service_start'))} thru {_d(p.get('service_end'))}", norm))
    story += [_strip(S, bal, inv.get("due_date")), Spacer(1, 6)]

    # Meter read
    story.append(Paragraph("Meter Read", head))
    mt = Table([["Meter", "Type", "Dates", "Days", "kWh Usage", "KW Demand", "Read"],
                [p.get("meter_number") or "", p.get("meter_type") or "",
                 f"{_d(p.get('service_start'))} - {_d(p.get('service_end'))}", _num(p.get("billing_days")),
                 _num(p.get("usage_kwh")), _num(p.get("kw_demand"), 2) if p.get("kw_demand") else "",
                 "Estimated" if p.get("is_estimated") else "Actual"]],
               colWidths=[1.2 * inch, 0.6 * inch, 1.6 * inch, 0.6 * inch, 1.2 * inch, 1.1 * inch, 1.2 * inch])
    mt.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, grid), ("BACKGROUND", (0, 0), (-1, 0), shade),
                            ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    story.append(mt)

    # Current charges
    story.append(Paragraph("Current Charges", head))
    story.append(Paragraph("Electric Service", bold))
    story.append(money_table(sec["electric"] + sec["tdsp"]))
    if sec["taxes"]:
        story.append(Paragraph("Sales &amp; Gross Receipt Taxes", bold))
        story.append(money_table(sec["taxes"]))
    story.append(money_table([], "Total Current Charges", bal["current_charges"]))

    # Payments and adjustments
    story.append(Paragraph("Payments and Adjustments", head))
    plines = [("Previous Balance", bal["previous_balance"])]
    for ln in data["lines"]:
        lbl = ENTRY_LABELS.get(ln["entry_type"], ln["entry_type"].replace("_", " ").title())
        if ln.get("posted_date"):
            lbl += f" on {_d(ln['posted_date'])}"
        if ln.get("description") and ln["entry_type"] not in ("payment", "late_fee"):
            lbl += f" - {ln['description']}"
        plines.append((lbl, ln["amount"]))
    story.append(money_table(plines, "Total Payments/Adjustments",
                             bal["adjustments_total"] - bal["payments_total"]))
    story.append(money_table([], "Total Amount Due", bal["amount_due"]))

    # Bottom band: notices on the left (as on the old bills), contract
    # details and usage history on the right.
    half = W / 2 - 6
    right = [Paragraph("Contract Details", head)]
    if p.get("contract_rate") is not None:
        right.append(Paragraph(f"Rate: ${Decimal(str(p['contract_rate'])):.5f} per kWh", small))
    usage = p.get("usage_kwh")
    if usage:
        avg = (bal["current_charges"] / Decimal(str(usage)) * 100).quantize(Decimal("0.001"))
        right.append(Paragraph(f"The average price you paid for electricity this period is {avg}\u00a2 per kWh.", small))
    if c.get("contract_start_date") and c.get("contract_end_date"):
        right.append(Paragraph(f"Your contract runs from {_d(c['contract_start_date'])} to {_d(c['contract_end_date'])}.", small))
    hist = (data.get("usage_history") or [])[-13:]
    if hist:
        right.append(Paragraph("Usage History (kWh)", head))
        right.append(_usage_chart(hist, half))

    left = _notices_table(S, data, half)
    band = Table([[left, right]], colWidths=[W / 2, W / 2])
    band.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [Spacer(1, 6), band]

    if stub:
        story += _stub(S, co, inv.get("account_number"), inv["invoice_number"], inv["invoice_date"],
                       _customer_name(c), bal["amount_due"], inv.get("due_date"), data["amount_after_due"])
    return story


def render_bill(data: dict) -> bytes:
    inv = data["invoice"]
    return _build(bill_story(data), inv["invoice_number"], data["draft"], data["company"]["brand"])


def bill_file_name(cust_id, bill_number, invoice_date, master: bool = False) -> str:
    """customerid_billnumber[_M]_yyyymmdd.pdf (user's rule; M only on a master bill)."""
    ymd = str(invoice_date or "")[:10].replace("-", "")
    parts = [str(cust_id or "").strip(), str(bill_number)] + (["M"] if master else []) + [ymd]
    return "_".join(p for p in parts if p) + ".pdf"


async def bill_pdf(db: AsyncSession, invoice_id: int) -> tuple[str, bytes]:
    data = await bill_data(db, invoice_id)
    inv = data["invoice"]
    name = bill_file_name(inv.get("account_number"), inv["invoice_number"], inv["invoice_date"])
    return name, render_bill(data)


# ---------------------------------------------------------------------------
# Master bill: one summary page, the master's own meter bill, a charge
# summary (one row per meter + a total row), then each sub meter's bill —
# the order of the old master bills. Each meter keeps its own invoice and
# ledger; the master bill only adds them up.
# ---------------------------------------------------------------------------

async def master_contract(db: AsyncSession, esi_id: str) -> dict:
    r = await db.execute(text("""
        SELECT cust_id, cust_type FROM contract_renewal
        WHERE premise_id = :esi AND status = 'active'
        ORDER BY contract_start_date DESC, serial DESC LIMIT 1
    """), {"esi": esi_id})
    m = r.mappings().first()
    return dict(m) if m else {}


async def sub_esis(db: AsyncSession, master_cust_id: str) -> list[str]:
    """Sub meters billed to this master: active Sub contracts whose
    master_customer_id (or bill_to_id, the old extract's field) is the
    master's customer number."""
    r = await db.execute(text("""
        SELECT DISTINCT premise_id FROM contract_renewal
        WHERE status = 'active' AND cust_type = 'Sub'
          AND (master_customer_id = :m OR bill_to_id = :m)
          AND premise_id IS NOT NULL AND premise_id <> ''
        ORDER BY premise_id
    """), {"m": master_cust_id})
    return [x[0] for x in r.all()]


async def _invoice_on(db: AsyncSession, esi_id: str, invoice_date) -> Optional[int]:
    r = await db.execute(text("""
        SELECT id FROM invoices
        WHERE esi_id = :esi AND invoice_date = :d AND status <> 'void'
        ORDER BY id DESC LIMIT 1
    """), {"esi": esi_id, "d": invoice_date})
    x = r.first()
    return x[0] if x else None


async def master_bill_data(db: AsyncSession, invoice_id: int) -> dict:
    """invoice_id = the master meter's own invoice. Every sub meter must have
    a (non-void) invoice with the same bill date, else BillPdfError naming the
    missing ESI IDs — a master bill is never printed with meters left out."""
    master = await bill_data(db, invoice_id)
    inv = master["invoice"]
    mc = await master_contract(db, inv["esi_id"])
    if (mc.get("cust_type") or "").lower() != "master":
        raise BillPdfError(f"ESI ID {inv['esi_id']} is not a master account")
    subs = await sub_esis(db, mc["cust_id"])
    subs = [e for e in subs if e != inv["esi_id"]]
    if not subs:
        raise BillPdfError(f"Master {mc['cust_id']} has no sub meters linked to it")
    ids, missing = [], []
    for e in subs:
        i = await _invoice_on(db, e, inv["invoice_date"])
        (ids.append(i) if i else missing.append(e))
    if missing:
        raise BillPdfError(f"No bill dated {inv['invoice_date']} for {len(missing)} sub meter(s): "
                           + ", ".join(missing))
    bills = [master] + [await bill_data(db, i) for i in ids]
    # Subs on a master are due on the master's due date (user, 2026-12-22).
    # A sub bill with another due date was made before the link or by hand:
    # refuse rather than print two due dates on one bill.
    off = [b["invoice"]["esi_id"] for b in bills[1:]
           if str(b["invoice"]["due_date"] or "")[:10] != str(inv["due_date"] or "")[:10]]
    if off:
        raise BillPdfError(f"{len(off)} sub meter bill(s) are not due on the master's due date "
                           f"{inv['due_date']}: " + ", ".join(off) + " (revert and bill again)")
    return master_figures(bills, mc["cust_id"])


def _row_parts(b: dict) -> dict:
    """One meter's charge-summary columns. Energy = supplier energy lines;
    Other = monthly charge and add-ons; Passthru = TDSP; Taxes = tax lines."""
    sec = charge_sections(b)
    z = Decimal("0.00")
    energy = sum((a for lbl, a in sec["electric"] if lbl.lower().startswith("energy")), z)
    other = sum((a for _, a in sec["electric"]), z) - energy
    return {"energy": energy, "other": other,
            "passthru": sum((a for _, a in sec["tdsp"]), z),
            "taxes": sum((a for _, a in sec["taxes"]), z)}


def master_figures(bills: list[dict], master_cust_id: str) -> dict:
    """Add up the meters' bills. bills[0] is the master's own meter. Pure."""
    z = Decimal("0.00")
    keys = ("previous_balance", "payments_total", "adjustments_total", "current_charges", "amount_due")
    total = {k: sum((b["balance"][k] for b in bills), z) for k in keys}
    rows = []
    for b in bills:
        p, bal = b["period"], b["balance"]
        rows.append({
            "esi_id": b["invoice"]["esi_id"],
            "account_number": b["invoice"].get("account_number"),
            "name": _customer_name(b["contract"]),
            "service_address": ", ".join(_addr(b["contract"], "premise")),
            "service_start": p.get("service_start"), "service_end": p.get("service_end"),
            "usage_kwh": Decimal(str(p.get("usage_kwh") or 0)),
            "previous_balance": bal["previous_balance"],
            "pay_adj": bal["adjustments_total"] - bal["payments_total"],
            **_row_parts(b),
            "current_charges": bal["current_charges"],
            "amount_due": bal["amount_due"],
        })
    row_total = {k: sum((r[k] for r in rows), Decimal("0")) for k in
                 ("usage_kwh", "previous_balance", "pay_adj", "energy", "passthru", "other",
                  "taxes", "current_charges", "amount_due")}
    # Usage history: kWh of all meters added up by the month the period ends.
    hist: dict[str, Decimal] = {}
    for b in bills:
        for h in b.get("usage_history") or []:
            se = h["service_end"]
            if isinstance(se, str):
                se = date.fromisoformat(se[:10])
            if se:
                k = se.strftime("%Y-%m")
                hist[k] = hist.get(k, Decimal("0")) + Decimal(str(h["usage_kwh"] or 0))
    history = [{"service_end": date(int(k[:4]), int(k[5:]), 1), "usage_kwh": v}
               for k, v in sorted(hist.items())][-13:]
    m = bills[0]
    return {
        "master_cust_id": master_cust_id,
        "bill_number": m["invoice"]["invoice_number"],
        "invoice": m["invoice"],
        "draft": any(b["draft"] for b in bills),
        "balance": total,
        "amount_after_due": sum((b["amount_after_due"] for b in bills), z),
        "rows": rows,
        "row_total": row_total,
        "usage_history": history,
        "bills": bills,
        "company": m["company"],
    }


def master_summary_story(m: dict, S: dict) -> list:
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
    W, norm, head = S["W"], S["norm"], S["head"]
    inv, bal, co = m["invoice"], m["balance"], m["company"]
    master = m["bills"][0]
    story = _header(S, co, [f"Acct #: {m['master_cust_id']}", f"Bill #: {m['bill_number']}",
                            f"Bill Date: {_d(inv['invoice_date'])}"],
                    m["draft"], master["contract"], service=False)
    story += [Paragraph("Master Summary", head), _strip(S, bal, inv.get("due_date")), Spacer(1, 6)]
    story.append(Paragraph("Payments and Adjustments", head))
    story.append(_money_table(S, [("Previous Balance", bal["previous_balance"]),
                                  ("Payments and Adjustments", bal["adjustments_total"] - bal["payments_total"])]))
    story.append(Paragraph(f"Account Summary ({len(m['rows'])} Accounts)", head))
    story.append(_money_table(S, [("Total Current Charges", bal["current_charges"])],
                              "Total Due Amount", bal["amount_due"]))
    half = W / 2 - 6
    right = []
    if m["usage_history"]:
        right = [Paragraph("Usage History (kWh, all accounts)", head), _usage_chart(m["usage_history"], half)]
    band = Table([[_notices_table(S, master, half), right]], colWidths=[W / 2, W / 2])
    band.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [Spacer(1, 10), band]
    story += _stub(S, co, m["master_cust_id"], m["bill_number"], inv["invoice_date"],
                   _customer_name(master["contract"]), bal["amount_due"], inv.get("due_date"),
                   m["amount_after_due"])
    return story


def charge_summary_story(m: dict, S: dict) -> list:
    from reportlab.platypus import Paragraph, Table, TableStyle
    tiny, grid = S["tiny"], S["grid"]
    inv = m["invoice"]
    cols = ["ESI ID / Cust Id", "Name and Service Address", "Period", "kWh Usage", "Prev. Bal",
            "Pay/Adjs", "Energy Chgs", "Passthru", "Other Chgs", "Sales & Gross Receipt Taxes",
            "Curr Chgs", "Due Amt"]
    t = [[Paragraph(f"<b>{c}</b>", tiny) for c in cols]]
    for r in m["rows"]:
        t.append([Paragraph(f"{r['esi_id']}<br/>{r['account_number'] or ''}", tiny),
                  Paragraph(f"{r['name']}<br/>{r['service_address']}", tiny),
                  f"{_d(r['service_start'])[:5]} - {_d(r['service_end'])[:5]}", _num(r["usage_kwh"]),
                  _usd(r["previous_balance"]), _usd(r["pay_adj"]), _usd(r["energy"]), _usd(r["passthru"]),
                  _usd(r["other"]), _usd(r["taxes"]), _usd(r["current_charges"]), _usd(r["amount_due"])])
    tt = m["row_total"]
    t.append([Paragraph(f"<b>Total - {len(m['rows'])} accounts</b>", tiny), "", "", _num(tt["usage_kwh"]),
              _usd(tt["previous_balance"]), _usd(tt["pay_adj"]), _usd(tt["energy"]), _usd(tt["passthru"]),
              _usd(tt["other"]), _usd(tt["taxes"]), _usd(tt["current_charges"]), _usd(tt["amount_due"])])
    inch = S["inch"]
    w = [1.0, 1.55, 0.6, 0.45, 0.55, 0.5, 0.55, 0.5, 0.5, 0.55, 0.55, 0.55]
    tbl = Table(t, colWidths=[x * inch for x in w], repeatRows=1)
    tbl.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 6.5), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
                             ("LINEBELOW", (0, 0), (-1, -1), 0.3, grid), ("BACKGROUND", (0, 0), (-1, 0), S["shade"]),
                             ("LINEABOVE", (0, -1), (-1, -1), 0.8, grid), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    return [Paragraph("Charge Summary", S["head"]),
            Paragraph(f"Acct #: {m['master_cust_id']}   Bill #: {m['bill_number']}   "
                      f"Bill Date: {_d(inv['invoice_date'])}", S["norm"]), tbl]


def render_master_bill(m: dict) -> bytes:
    from reportlab.platypus import PageBreak
    S = _styles()
    story = master_summary_story(m, S) + [PageBreak()]
    story += bill_story(m["bills"][0], S, stub=False) + [PageBreak()]
    story += charge_summary_story(m, S)
    for b in m["bills"][1:]:
        story += [PageBreak()] + bill_story(b, S, stub=False)
    return _build(story, m["bill_number"], m["draft"], m["company"]["brand"])


async def master_bill_pdf(db: AsyncSession, invoice_id: int) -> tuple[str, bytes]:
    m = await master_bill_data(db, invoice_id)
    name = bill_file_name(m["master_cust_id"], m["bill_number"], m["invoice"]["invoice_date"], master=True)
    return name, render_master_bill(m)
