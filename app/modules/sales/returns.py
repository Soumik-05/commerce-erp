"""Sales returns (roadmap 1.7): goods a customer sends back from an invoiced shipment. A return is the warehouse side,
as a shipment is: the goods come back into a warehouse of the company (the shipment's by default; a non-sellable one,
a returns quarantine, keeps them out of sale) at the cost they left with, posted Dr 1200 Inventory / Cr 5000 COGS (an
SO_RETURN entry and movements, ref the order, as shipments). Its credit note, the accounts side as an invoice is,
reduces what the customer owes.

Only invoiced shipments are returned: one not invoiced yet is reversed whole and shipped again (0.2.6, 1.3). A line
never takes back more than its shipment line less its other posted returns; the return that completes a shipment line
takes what is left of its value, so a full return brings back exactly the value that left. A return is reversed whole,
once, only if its stock has not been used since; returned goods are not shipped again on the order (a replacement is a
new order).

Locks, one order for every path: the order, the shipment (or the return), the finance settings (posting_date), the
stock rows in one sorted pass, the number counter last."""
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
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory

from . import service as orders
from .models import CreditNote, SalesOrder, SalesReturn, SalesReturnLine, Shipment

ZERO, Q4 = Decimal("0.00"), Decimal("0.0001")
RETURN_STATUSES = ("posted", "reversed")


def returned(db: Session, tenant_id: int, shipment_line_ids) -> dict[int, tuple[Decimal, Decimal]]:
    """{shipment line id: (qty, value)} its posted returns brought back."""
    ids = list(shipment_line_ids)
    if not ids:
        return {}
    rows = db.execute(select(SalesReturnLine.shipment_line_id, func.sum(SalesReturnLine.qty), func.sum(SalesReturnLine.value))
                      .join(SalesReturn, (SalesReturn.tenant_id == SalesReturnLine.tenant_id)
                            & (SalesReturn.id == SalesReturnLine.return_id))
                      .where(SalesReturnLine.tenant_id == tenant_id, SalesReturnLine.shipment_line_id.in_(ids),
                             SalesReturn.status == "posted")
                      .group_by(SalesReturnLine.shipment_line_id)).all()
    return {r[0]: (Decimal(r[1]), Decimal(r[2])) for r in rows}


def _shipment(db: Session, ctx: Ctx, so: SalesOrder, shipment_id: int) -> Shipment:
    s = db.scalar(select(Shipment).where(Shipment.tenant_id == ctx.tenant_id, Shipment.id == shipment_id,
                                         Shipment.so_id == so.id)
                  .options(selectinload(Shipment.lines)).with_for_update().execution_options(populate_existing=True))
    if s is None:
        raise DomainError(404, "Shipment not found")
    return s


def create_return(db: Session, ctx: Ctx, so_id: int, shipment_id: int, lines: list[dict], reason: str,
                  warehouse_id: int | None = None, posting_date: date | None = None) -> tuple[SalesReturn, SalesOrder]:
    """Brings back these quantities of one invoiced shipment's lines ([{line_id (the shipment line), qty}]) into
    warehouse_id (default the shipment's), dated posting_date (default the company's today; on or after the order's
    last posting): the return and the order. 404 another order's shipment or another company's warehouse; 409 a
    reversed shipment, one not invoiced ("Only an invoiced shipment is returned: ..."), a line over what it shipped less
    its earlier returns ("Return exceeds what was shipped"); 422 a line not on the shipment or listed twice."""
    so = orders.get_so(db, ctx, so_id)
    shipment = _shipment(db, ctx, so, shipment_id)
    if shipment.status != "posted":
        raise DomainError(409, "This shipment is reversed")
    if not orders.shipment_invoices(db, ctx.tenant_id, [shipment.id]):
        raise DomainError(409, "Only an invoiced shipment is returned: reverse a shipment not invoiced yet")
    by_id, seen = {sl.id: sl for sl in shipment.lines}, set()
    for r in lines:
        if r["line_id"] not in by_id:
            raise DomainError(422, f"Line {r['line_id']} is not on this shipment")
        if r["line_id"] in seen:
            raise DomainError(422, f"Line {r['line_id']} is listed twice")
        seen.add(r["line_id"])
    before = returned(db, ctx.tenant_id, list(by_id))
    for r in lines:
        sl, (qty, _) = by_id[r["line_id"]], before.get(r["line_id"], (ZERO, ZERO))
        if qty + r["qty"] > sl.qty:
            raise DomainError(409, "Return exceeds what was shipped", {
                "line_id": sl.id, "shipped": str(sl.qty.quantize(Q4)), "returned": str(qty.quantize(Q4)),
                "returnable": str((sl.qty - qty).quantize(Q4))})
    wh_id = shipment.warehouse_id if warehouse_id is None else warehouse_id
    inventory.ensure_warehouse(db, ctx.tenant_id, wh_id)
    day = finance.posting_date(db, ctx.tenant_id, posting_date, orders._postings(db, ctx.tenant_id, so.id))
    inventory.lock_balances(db, ctx.tenant_id, receipts=[(by_id[r["line_id"]].item_id, wh_id) for r in lines])
    rows, total = [], ZERO
    for r in sorted(lines, key=lambda r: (by_id[r["line_id"]].item_id, r["line_id"])):   # rows locked; in item order
        sl, (qty, value) = by_id[r["line_id"]], before.get(r["line_id"], (ZERO, ZERO))
        back = sl.value - value if qty + r["qty"] == sl.qty else gst.round_paisa(sl.value * r["qty"] / sl.qty)
        moved = inventory.receive(db, ctx, sl.item_id, wh_id, r["qty"], ZERO, "SO_RETURN", so.id, total_value=back,
                                  entry_date=day)
        rows.append(SalesReturnLine(tenant_id=ctx.tenant_id, shipment_line_id=sl.id, so_line_id=sl.so_line_id,
                                    item_id=sl.item_id, qty=r["qty"], value=back, ledger_id=moved.ledger_id))
        total += back
    number = next_number(db, ctx.tenant_id, "SR", fy_short(day), width=6)
    entry = finance.post_journal(db, ctx.tenant_id, "SO_RETURN", so.id, f"Return {number} of {so.number} ({shipment.number})",
                                 [("1200", total, 0), ("5000", 0, total)], entry_date=day, user_id=ctx.user_id)
    ret = SalesReturn(tenant_id=ctx.tenant_id, number=number, so_id=so.id, shipment_id=shipment.id, warehouse_id=wh_id,
                      entry_date=day, value=total, entry_id=entry.id, status="posted", reason=reason,
                      created_by=ctx.user_id, lines=rows)
    db.add(ret)
    lines_by_id = {ln.id: ln for ln in so.lines}
    for row in rows:
        lines_by_id[row.so_line_id].returned_qty += row.qty
    db.flush()
    audit(db, ctx, "sales_order", so.id, "return", {
        "return_id": ret.id, "number": number, "shipment": shipment.number, "warehouse_id": wh_id, "reason": reason,
        "lines": [{"shipment_line_id": row.shipment_line_id, "qty": str(row.qty), "value": str(row.value)} for row in rows],
        "value": str(total), "posting_date": day.isoformat()})
    return ret, so


def _locked(db: Session, ctx: Ctx, so: SalesOrder, return_id: int) -> SalesReturn:
    r = db.scalar(select(SalesReturn).where(SalesReturn.tenant_id == ctx.tenant_id, SalesReturn.id == return_id,
                                            SalesReturn.so_id == so.id)
                  .options(selectinload(SalesReturn.lines)).with_for_update().execution_options(populate_existing=True))
    if r is None:
        raise DomainError(404, "Return not found")
    return r


def reverse_return(db: Session, ctx: Ctx, so_id: int, return_id: int, reason: str,
                   posting_date: date | None = None) -> SalesOrder:
    """Undoes a return keyed in error (posting.reverse; never one's own unless admin): its stock goes back out at the
    value it came in with, its entry is reversed, its quantities no longer count as returned. 409 "Already reversed";
    409 once it has its credit note (which is never reversed); 409 when its stock may have been used since (an issue of
    the item at that warehouse since) or is reserved. The order. Lock order: order, return, finance settings, stock rows (inventory.reverse)."""
    so = orders.get_so(db, ctx, so_id)
    ret = _locked(db, ctx, so, return_id)
    if ret.status != "posted":
        raise DomainError(409, "Already reversed")
    note = db.scalar(select(CreditNote).where(CreditNote.tenant_id == ctx.tenant_id, CreditNote.return_id == ret.id))
    if note is not None:
        raise DomainError(409, "This return has a credit note: it stands", {"credit_note_id": note.id, "number": note.number})
    identity.ensure_may_reverse(ctx, {ret.created_by})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, orders._postings(db, ctx.tenant_id, so.id))
    value = inventory.reverse(db, ctx, [ln.ledger_id for ln in ret.lines], entry_date=day)
    finance.reverse_entry(db, ctx, ret.entry_id, f"Reversal of return {ret.number} of {so.number}", entry_date=day)
    by_id = {ln.id: ln for ln in so.lines}
    for ln in ret.lines:
        by_id[ln.so_line_id].returned_qty -= ln.qty
    ret.status = "reversed"
    db.flush()
    audit(db, ctx, "sales_order", so.id, "reverse_return", {"return_id": ret.id, "number": ret.number, "reason": reason,
          "value": str(-value), "posting_date": day.isoformat()})
    return so


def order_returns(db: Session, tenant_id: int, so_id: int) -> list[SalesReturn]:
    """The order's returns, oldest first, lines loaded; 404 another company's order."""
    so = orders.find_so(db, tenant_id, so_id)
    return list(db.scalars(select(SalesReturn).where(SalesReturn.tenant_id == tenant_id, SalesReturn.so_id == so.id)
                           .options(selectinload(SalesReturn.lines)).order_by(SalesReturn.id)))


def _with_numbers(q):
    return q.add_columns(SalesOrder.number, Shipment.number).join(
        SalesOrder, (SalesOrder.tenant_id == SalesReturn.tenant_id) & (SalesOrder.id == SalesReturn.so_id)).join(
        Shipment, (Shipment.tenant_id == SalesReturn.tenant_id) & (Shipment.id == SalesReturn.shipment_id))


def list_returns(db: Session, tenant_id: int, start: date | None, end: date | None, status: str | None, limit: int,
                 offset: int) -> list[tuple[SalesReturn, str, str]]:
    """The company's returns, newest first, each with its order's and shipment's numbers: dated start to end, posted or
    reversed."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    if status is not None and status not in RETURN_STATUSES:
        raise DomainError(422, "Unknown status", {"allowed": list(RETURN_STATUSES)})
    q = _with_numbers(select(SalesReturn)).where(SalesReturn.tenant_id == tenant_id)
    if start:
        q = q.where(SalesReturn.entry_date >= start)
    if end:
        q = q.where(SalesReturn.entry_date <= end)
    if status:
        q = q.where(SalesReturn.status == status)
    q = q.options(selectinload(SalesReturn.lines)).order_by(SalesReturn.entry_date.desc(), SalesReturn.id.desc())
    return [tuple(r) for r in db.execute(q.limit(limit).offset(offset)).all()]


def get_return(db: Session, tenant_id: int, return_id: int) -> tuple[SalesReturn, str, str]:
    """One return with its order's and shipment's numbers; 404 another company's or an unknown one."""
    row = db.execute(_with_numbers(select(SalesReturn)).where(SalesReturn.tenant_id == tenant_id,
                                                              SalesReturn.id == return_id)
                     .options(selectinload(SalesReturn.lines))).first()
    if row is None:
        raise DomainError(404, "Return not found")
    return tuple(row)
