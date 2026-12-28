"""Credit notes (roadmap 1.7): the tax document that gives back what a return brought back, one per return, as one
invoice per shipment. Each line takes the invoice line's taxable value and tax in proportion to the quantity that came
back (half up to the paisa, each of CGST, SGST and IGST on its own, never more than the invoice line has left), and the
credit note that completes an invoice line takes what is left of it, so an invoice line's credit notes add up to it
exactly and their GST split matches the invoice. Flat invoices (before 1.4): taxable value and tax the same way, the
tax to 2100.

Books, one entry (CREDIT_NOTE, ref the order): Dr 4100 Sales Returns the net, Dr 2101 / 2102 / 2103 (flat: 2100) the
tax; Cr 1100 what the invoice leaves open, first; the rest is money the customer paid: the invoice's allocations are
taken off, newest first, back to their receipts' advances (Cr 2300), to be allocated again or refunded. So 1100 stays
the open invoices and 2300 the receipts' unallocated. A credit note with GST is refused after 30 November following the
invoice's financial year (CGST Act section 34(2)). A credit note is never changed or reversed.

Locks, the receipts' order: the customer's partner row, the order, the return, the invoice's balance row, the receipts
paying it (by id), the finance settings (posting_date), the number counter last."""
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core import gst
from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import fy_short, next_number
from app.modules.finance import service as finance
from app.modules.partners import service as partners

from . import receipts, returns
from . import service as orders
from .models import CreditNote, CreditNoteLine, Invoice, InvoiceLine, SalesOrder

ZERO = Decimal("0.00")
PARTS = ("taxable", "cgst", "sgst", "igst", "tax")
TOO_LATE = "Too late for a GST credit note on this invoice"


def notes_for_returns(db: Session, tenant_id: int, return_ids) -> dict[int, tuple[int, str]]:
    """{return id: (credit note id, number)} of those returns that have one."""
    ids = list(return_ids)
    if not ids:
        return {}
    return {r: (i, n) for r, i, n in db.execute(select(CreditNote.return_id, CreditNote.id, CreditNote.number)
                                                .where(CreditNote.tenant_id == tenant_id, CreditNote.return_id.in_(ids)))}


def notes_for_invoices(db: Session, tenant_id: int, invoice_ids) -> dict[int, list[dict]]:
    """{invoice id: [its credit notes: id, number, note_date, total]}, oldest first."""
    ids = list(invoice_ids)
    if not ids:
        return {}
    out: dict[int, list[dict]] = {}
    for n in db.scalars(select(CreditNote).where(CreditNote.tenant_id == tenant_id, CreditNote.invoice_id.in_(ids))
                        .order_by(CreditNote.id)):
        out.setdefault(n.invoice_id, []).append({"id": n.id, "number": n.number, "note_date": n.note_date,
                                                 "total": n.total})
    return out


def _credited_so_far(db: Session, tenant_id: int, invoice_line_ids) -> dict[int, dict]:
    """{invoice line id: the quantity and amounts its credit notes took so far}."""
    ids = list(invoice_line_ids)
    if not ids:
        return {}
    rows = db.execute(select(CreditNoteLine.invoice_line_id, func.sum(CreditNoteLine.qty),
                             func.sum(CreditNoteLine.taxable_value), func.sum(CreditNoteLine.cgst),
                             func.sum(CreditNoteLine.sgst), func.sum(CreditNoteLine.igst), func.sum(CreditNoteLine.tax))
                      .where(CreditNoteLine.tenant_id == tenant_id, CreditNoteLine.invoice_line_id.in_(ids))
                      .group_by(CreditNoteLine.invoice_line_id)).all()
    return {r[0]: {"qty": Decimal(r[1]), "taxable": Decimal(r[2]), "cgst": Decimal(r[3] or 0), "sgst": Decimal(r[4] or 0),
                   "igst": Decimal(r[5] or 0), "tax": Decimal(r[6])} for r in rows}


def _amounts(il: InvoiceLine) -> dict[str, Decimal]:
    return {"taxable": il.taxable_value, "cgst": il.cgst or ZERO, "sgst": il.sgst or ZERO, "igst": il.igst or ZERO,
            "tax": il.tax}


def _lines(ret, by_shipment_line: dict[int, InvoiceLine], prev: dict, flat: bool) -> list[CreditNoteLine]:
    """The credit note's lines: per return line, its invoice line's amounts in proportion to the quantity back, never
    more than what the line has left; the one that completes the invoice line takes what is left of each."""
    zero = {"qty": ZERO, **{p: ZERO for p in PARTS}}
    out = []
    for rl in sorted(ret.lines, key=lambda x: x.id):
        il = by_shipment_line[rl.shipment_line_id]
        before, whole = prev.get(il.id, zero), _amounts(il)
        left = {p: whole[p] - before[p] for p in PARTS}
        if before["qty"] + rl.qty == il.qty:
            amounts = left
        else:
            amounts = {p: min(gst.round_paisa(whole[p] * rl.qty / il.qty), left[p]) for p in PARTS}
        if not flat:
            amounts["tax"] = amounts["cgst"] + amounts["sgst"] + amounts["igst"]
        out.append(CreditNoteLine(tenant_id=ret.tenant_id, invoice_line_id=il.id, return_line_id=rl.id, item_id=il.item_id,
                                  description=il.description, uom=il.uom, hsn_code=il.hsn_code, gst_rate=il.gst_rate,
                                  qty=rl.qty, unit_price=il.unit_price, taxable_value=amounts["taxable"],
                                  cgst=None if flat else amounts["cgst"], sgst=None if flat else amounts["sgst"],
                                  igst=None if flat else amounts["igst"], tax=amounts["tax"]))
    return out


def issue(db: Session, ctx: Ctx, so_id: int, return_id: int, reason: str | None = None,
          posting_date: date | None = None) -> tuple[CreditNote, SalesOrder]:
    """The credit note of one posted return of the order, dated posting_date (default the company's today; on or after
    the order's last posting and those of the receipts paying the invoice), reason default the return's: the credit
    note and the order, whose due, paid and status follow. 404 another order's return; 409 a reversed return, one that
    already has its credit note, or a GST invoice past its credit note time limit."""
    so = orders.find_so(db, ctx.tenant_id, so_id)
    partners.lock_partner(db, ctx.tenant_id, so.customer_id)
    so = orders.get_so(db, ctx, so_id)
    ret = returns._locked(db, ctx, so, return_id)
    if ret.status != "posted":
        raise DomainError(409, "This return is reversed")
    done = notes_for_returns(db, ctx.tenant_id, [ret.id]).get(ret.id)
    if done:
        raise DomainError(409, "This return already has a credit note", {"credit_note_id": done[0], "number": done[1]})
    found = list(db.scalars(select(InvoiceLine).where(
        InvoiceLine.tenant_id == ctx.tenant_id, InvoiceLine.shipment_line_id.in_([rl.shipment_line_id for rl in ret.lines]))))
    by_shipment_line = {il.shipment_line_id: il for il in found}
    invoice_ids = {il.invoice_id for il in found}
    if len(invoice_ids) != 1 or len(by_shipment_line) != len(ret.lines):   # a return is of an invoiced shipment
        raise RuntimeError(f"return {ret.id}: its lines are not billed by one invoice")
    inv = db.scalar(select(Invoice).where(Invoice.tenant_id == ctx.tenant_id, Invoice.id == invoice_ids.pop())
                    .options(selectinload(Invoice.lines)))
    sos, bals = receipts._lock(db, ctx, [inv])
    so = sos[so.id]
    paying = receipts.receipts_paying(db, ctx, inv.id)
    day = finance.posting_date(db, ctx.tenant_id, posting_date, orders._postings(db, ctx.tenant_id, so.id))
    if day < ret.entry_date:
        raise DomainError(409, "This document already has a later posting", {"last_posting_date": ret.entry_date.isoformat()})
    for r in paying:
        receipts.ensure_after(r, day)
    last = gst.credit_note_last_day(inv.invoice_date)
    if inv.tax_total > 0 and day > last:
        raise DomainError(409, TOO_LATE, {"invoice_id": inv.id, "number": inv.number, "last_day": last.isoformat()})
    flat = inv.tax_mode == "flat"
    lines = _lines(ret, by_shipment_line, _credited_so_far(db, ctx.tenant_id, [il.id for il in found]), flat)
    net = sum((ln.taxable_value for ln in lines), ZERO)
    split = {p: ZERO if flat else sum((getattr(ln, p) for ln in lines), ZERO) for p in ("cgst", "sgst", "igst")}
    tax = sum((ln.tax for ln in lines), ZERO)
    total = net + tax
    bal = bals[inv.id]
    from_open = min(total, receipts._open(bal))
    paid_back = total - from_open
    number = next_number(db, ctx.tenant_id, "CN", fy_short(day), width=6)
    debits = [("2100", tax, 0)] if flat else [(code, split[p], 0) for code, p in
                                              (("2101", "cgst"), ("2102", "sgst"), ("2103", "igst"))]
    entry = finance.post_journal(db, ctx.tenant_id, "CREDIT_NOTE", so.id, f"Credit note {number} ({inv.number}, {so.number})",
                                 [("4100", net, 0), *debits, ("1100", 0, from_open), ("2300", 0, paid_back)],
                                 entry_date=day, user_id=ctx.user_id)
    note = CreditNote(tenant_id=ctx.tenant_id, number=number, so_id=so.id, invoice_id=inv.id, return_id=ret.id,
                      customer_id=inv.customer_id, note_date=day, tax_mode=inv.tax_mode, place_of_supply=inv.place_of_supply,
                      supply=inv.supply, net_total=net, cgst_total=split["cgst"], sgst_total=split["sgst"],
                      igst_total=split["igst"], tax_total=tax, total=total, reason=reason or ret.reason, entry_id=entry.id,
                      seller_name=inv.seller_name, seller_address=inv.seller_address, seller_gstin=inv.seller_gstin,
                      seller_state=inv.seller_state, buyer_name=inv.buyer_name, buyer_address=inv.buyer_address,
                      buyer_gstin=inv.buyer_gstin, buyer_state=inv.buyer_state, created_by=ctx.user_id, lines=lines)
    db.add(note)
    db.flush()
    taken = receipts.take_back(db, ctx, inv, paid_back, day, sos, bals, paying, entry.id) if paid_back else []
    bal.credited += total
    so.credited += total
    orders._settle(so)
    db.flush()
    audit(db, ctx, "sales_order", so.id, "credit_note", {
        "credit_note_id": note.id, "number": number, "invoice": inv.number, "return": ret.number, "total": str(total),
        "from_open": str(from_open), "to_advances": taken, "posting_date": day.isoformat()})
    return note, so


def order_notes(db: Session, tenant_id: int, so_id: int) -> list[CreditNote]:
    """The order's credit notes, oldest first, lines loaded; 404 another company's order."""
    so = orders.find_so(db, tenant_id, so_id)
    return list(db.scalars(select(CreditNote).where(CreditNote.tenant_id == tenant_id, CreditNote.so_id == so.id)
                           .options(selectinload(CreditNote.lines)).order_by(CreditNote.id)))


def _with_numbers(q):
    return q.add_columns(SalesOrder.number, Invoice.number, Invoice.invoice_date).join(
        SalesOrder, (SalesOrder.tenant_id == CreditNote.tenant_id) & (SalesOrder.id == CreditNote.so_id)).join(
        Invoice, (Invoice.tenant_id == CreditNote.tenant_id) & (Invoice.id == CreditNote.invoice_id))


def list_notes(db: Session, tenant_id: int, customer_id: int | None, start: date | None, end: date | None, limit: int,
               offset: int) -> list[tuple]:
    """The company's credit notes, newest first, each with its order's number and its invoice's number and date: of one
    customer, dated start to end."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    q = _with_numbers(select(CreditNote)).where(CreditNote.tenant_id == tenant_id)
    if customer_id is not None:
        q = q.where(CreditNote.customer_id == customer_id)
    if start:
        q = q.where(CreditNote.note_date >= start)
    if end:
        q = q.where(CreditNote.note_date <= end)
    q = q.options(selectinload(CreditNote.lines)).order_by(CreditNote.note_date.desc(), CreditNote.id.desc())
    return [tuple(r) for r in db.execute(q.limit(limit).offset(offset)).all()]


def get_note(db: Session, tenant_id: int, note_id: int) -> tuple:
    """One credit note with its order's number and its invoice's number and date; 404 another company's."""
    row = db.execute(_with_numbers(select(CreditNote)).where(CreditNote.tenant_id == tenant_id, CreditNote.id == note_id)
                     .options(selectinload(CreditNote.lines))).first()
    if row is None:
        raise DomainError(404, "Credit note not found")
    return tuple(row)


