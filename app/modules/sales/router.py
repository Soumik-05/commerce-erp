from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run
from app.core.schemas import PaymentIn, PostingIn, ReverseIn, posting_body

from . import aging, credit_notes, receipts, returns
from . import service as sales
from .schemas import (AllocateIn, CreditNoteIn, ReceiptIn, RefundIn, ReturnIn, ShipmentIn, SOCancelIn, SOIn, credit_note_dict,
                      invoice_dict, receipt_dict, return_dict, shipment_dict, so_dict)

router = APIRouter(tags=["operations"], route_class=AuthFirstRoute)
reports = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/sales-orders")
def list_sos(status: str | None = None, customer_id: int | None = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("sales.read")),
             db: Session = Depends(get_db)):
    return out([so_dict(r) for r in sales.list_sos(db, ctx.tenant_id, status, customer_id, limit, offset)])


@router.get("/sales-orders/{so_id}")
def get_so(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    return out(so_dict(sales.find_so(db, ctx.tenant_id, so_id), ctx))


@router.post("/sales-orders", status_code=201)
def create_so(b: SOIn, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db),
              key: str | None = Idem):
    return _run(db, ctx, key, "so.create", lambda: sales.create_so(
        db, ctx, b.customer_id, b.warehouse_id, [l.model_dump() for l in b.lines], b.place_of_supply), so_dict,
        b.model_dump_json())


@router.post("/sales-orders/{so_id}/confirm")
def confirm_so(so_id: int, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db)):
    so = sales.confirm(db, ctx, so_id)
    db.commit()
    return out(so_dict(so))


@router.post("/sales-orders/{so_id}/cancel")
def cancel_so(so_id: int, b: SOCancelIn, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db),
              key: str | None = Idem):
    """A draft or confirmed order whole, or a partially shipped order's unshipped rest (roadmap 1.5), with a reason
    (audited with its scope: "whole order" or "unshipped rest"); the stock reserved for what is cancelled is
    released. The order as it now stands."""
    return _run(db, ctx, key, f"so.cancel.{so_id}", lambda: sales.cancel(db, ctx, so_id, b.reason), so_dict,
                b.model_dump_json())


@router.post("/sales-orders/{so_id}/ship")
def ship_so(so_id: int, b: PostingIn | None = None, ctx: Ctx = Depends(require("sales.write")),
            db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.ship.{so_id}", lambda: sales.ship(db, ctx, so_id, b and b.posting_date), so_dict,
                posting_body(b))


@router.post("/sales-orders/{so_id}/invoice")
def invoice_so(so_id: int, b: PostingIn | None = None, ctx: Ctx = Depends(require("sales.write")),
               db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.invoice.{so_id}", lambda: sales.invoice(db, ctx, so_id, b and b.posting_date),
                so_dict, posting_body(b))


@router.post("/sales-orders/{so_id}/payments")
def pay_so(so_id: int, b: PaymentIn, ctx: Ctx = Depends(require("finance.write")),
           db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.pay.{so_id}", lambda: sales.receive_payment(db, ctx, so_id, b.amount, b.posting_date),
                so_dict, b.model_dump_json(exclude_none=True))


@router.get("/sales-orders/{so_id}/shipments")
def so_shipments(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's shipments, oldest first: id (to reverse one), number, warehouse, posting_date, value (cost of goods
    sold), status (posted or reversed), who posted it, its invoice (id and number, null while not invoiced) and its
    lines, each with what its posted returns brought back (returned_qty, roadmap 1.7)."""
    found = sales.shipments(db, ctx.tenant_id, so_id)
    invoiced = sales.shipment_invoices(db, ctx.tenant_id, [s.id for s in found])
    back = returns.returned(db, ctx.tenant_id, [l.id for s in found for l in s.lines])
    return out([shipment_dict(s, invoiced.get(s.id), back, ctx) for s in found])


def _invoices(db: Session, ctx: Ctx, rows) -> list[dict]:
    """[(invoice, its order's number)] as answers, with what is paid on each (roadmap 1.6) and its credit notes (1.7)."""
    ids = [i.id for i, _ in rows]
    paid, notes = receipts.balances(db, ctx.tenant_id, ids), credit_notes.notes_for_invoices(db, ctx.tenant_id, ids)
    return [invoice_dict(i, n, paid.get(i.id), notes.get(i.id)) for i, n in rows]


@router.get("/sales-orders/{so_id}/invoices")
def so_invoices(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's tax invoices, oldest first, with their lines (roadmap 1.5) and what is paid on each (1.6)."""
    return out(_invoices(db, ctx, [(i, None) for i in sales.invoices(db, ctx.tenant_id, so_id)]))


@router.get("/invoices")
def list_invoices(customer_id: int | None = None, start: Annotated[date | None, Query(alias="from")] = None,
                  to: date | None = None, payment_status: str | None = None, limit: int = Page["limit"],
                  offset: int = Page["offset"], ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The company's tax invoices, newest first: of one customer, dated from..to (both included), by payment_status
    (unpaid, partly_paid, paid, or open: not fully paid), paged."""
    return out(_invoices(db, ctx, sales.list_invoices(db, ctx.tenant_id, customer_id, start, to, limit, offset,
                                                      payment_status)))


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """One tax invoice with everything its print needs: seller and buyer as they were, lines and GST (roadmap 1.5),
    and what is paid on it (1.6)."""
    return out(_invoices(db, ctx, [sales.get_invoice(db, ctx.tenant_id, invoice_id)])[0])


@router.get("/customers/{customer_id}/open-invoices")
def customer_open_invoices(customer_id: int, ctx: Ctx = Depends(require("finance.write")),
                           db: Session = Depends(get_db)):
    """The customer's invoices not fully paid, oldest first (due date, then invoice date), with what each leaves open:
    what a new receipt pays by default (roadmap 1.6)."""
    return out(_invoices(db, ctx, [(i, None) for i in receipts.customer_open_invoices(db, ctx, customer_id)]))


@router.post("/sales-orders/{so_id}/shipments", status_code=201)
def create_shipment(so_id: int, b: ShipmentIn, ctx: Ctx = Depends(require("sales.write")),
                    db: Session = Depends(get_db), key: str | None = Idem):
    """Ships these quantities of the order's lines (roadmap 1.3): the shipment, with the order as it now stands. 409
    "Shipment exceeds the quantity left to ship"; 422 a line not on the order or listed twice."""
    return _run(db, ctx, key, f"so.shipment.{so_id}", lambda: sales.create_shipment(
        db, ctx, so_id, [l.model_dump() for l in b.lines], b.warehouse_id, b.posting_date),
        lambda r: {**shipment_dict(r[0]), "order": so_dict(r[1])}, b.model_dump_json(exclude_none=True))


@router.post("/sales-orders/{so_id}/shipments/{shipment_id}/invoice", status_code=201)
def invoice_so_shipment(so_id: int, shipment_id: int, b: PostingIn | None = None,
                        ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db), key: str | None = Idem):
    """Invoices one posted shipment of the order (roadmap 1.5): its tax invoice, with the order as it now stands. 409
    "This shipment is already invoiced" (detail: its invoice) or "This shipment is reversed"; 404 another order's."""
    return _run(db, ctx, key, f"so.shipment.invoice.{so_id}.{shipment_id}",
                lambda: sales.invoice_shipment(db, ctx, so_id, shipment_id, b and b.posting_date),
                lambda r: {**invoice_dict(r[0], r[1].number), "order": so_dict(r[1])}, posting_body(b))


@router.post("/sales-orders/{so_id}/shipments/{shipment_id}/reverse")
def reverse_so_shipment(so_id: int, shipment_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                        db: Session = Depends(get_db), key: str | None = Idem):
    """Reverses one shipment of the order: the order as it now stands."""
    return _run(db, ctx, key, f"so.shipment.reverse.{so_id}.{shipment_id}",
                lambda: sales.reverse_one_shipment(db, ctx, so_id, shipment_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


@router.post("/sales-orders/{so_id}/shipments/{shipment_id}/returns", status_code=201)
def create_return(so_id: int, shipment_id: int, b: ReturnIn, ctx: Ctx = Depends(require("sales.write")),
                  db: Session = Depends(get_db), key: str | None = Idem):
    """Goods back from one invoiced shipment of the order (roadmap 1.7), into the warehouse given (default the
    shipment's) at the cost they left with: the return, with the order as it now stands. 409 "Return exceeds what was
    shipped", "Only an invoiced shipment is returned: reverse a shipment not invoiced yet"; 422 a line not on the
    shipment or listed twice."""
    return _run(db, ctx, key, f"so.return.{so_id}.{shipment_id}", lambda: returns.create_return(
        db, ctx, so_id, shipment_id, [l.model_dump() for l in b.lines], b.reason, b.warehouse_id, b.posting_date),
        lambda r: {**return_dict(r[0], r[1].number), "order": so_dict(r[1])}, b.model_dump_json(exclude_none=True))


@router.get("/sales-orders/{so_id}/returns")
def so_returns(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's returns, oldest first, with their lines and credit notes (roadmap 1.7)."""
    found = returns.order_returns(db, ctx.tenant_id, so_id)
    notes = credit_notes.notes_for_returns(db, ctx.tenant_id, [r.id for r in found])
    return out([return_dict(r, note=notes.get(r.id), ctx=ctx) for r in found])


@router.post("/sales-orders/{so_id}/returns/{return_id}/reverse")
def reverse_return(so_id: int, return_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                   db: Session = Depends(get_db), key: str | None = Idem):
    """Undoes a return keyed in error (its stock goes back out, if not used since): the order as it now stands."""
    return _run(db, ctx, key, f"so.return.reverse.{so_id}.{return_id}",
                lambda: returns.reverse_return(db, ctx, so_id, return_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


@router.get("/sales-returns")
def list_returns(start: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
                 status: str | None = None, limit: int = Page["limit"], offset: int = Page["offset"],
                 ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The company's sales returns, newest first: dated from..to (both included), posted or reversed, paged."""
    found = returns.list_returns(db, ctx.tenant_id, start, to, status, limit, offset)
    notes = credit_notes.notes_for_returns(db, ctx.tenant_id, [r[0].id for r in found])
    return out([return_dict(*r, note=notes.get(r[0].id)) for r in found])


@router.get("/sales-returns/{return_id}")
def get_return(return_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """One sales return with its lines and its credit note."""
    found = returns.get_return(db, ctx.tenant_id, return_id)
    return out(return_dict(*found, note=credit_notes.notes_for_returns(db, ctx.tenant_id, [return_id]).get(return_id),
                           ctx=ctx))


@router.post("/sales-orders/{so_id}/returns/{return_id}/credit-note", status_code=201)
def issue_credit_note(so_id: int, return_id: int, b: CreditNoteIn | None = None, ctx: Ctx = Depends(require("sales.write")),
                      db: Session = Depends(get_db), key: str | None = Idem):
    """The credit note of one return of the order (roadmap 1.7): the invoice's amounts in proportion to what came back,
    crediting what the invoice leaves open first and giving the rest back to the receipts that paid it as advances.
    201 the credit note with the order as it now stands. 409 "This return already has a credit note", "This return is
    reversed", "Too late for a GST credit note on this invoice"."""
    b = b or CreditNoteIn()
    return _run(db, ctx, key, f"so.credit_note.{so_id}.{return_id}",
                lambda: credit_notes.issue(db, ctx, so_id, return_id, b.reason, b.posting_date),
                lambda r: {**_note(db, ctx, r[0].id), "order": so_dict(r[1])}, b.model_dump_json(exclude_none=True))


def _note(db: Session, ctx: Ctx, note_id: int) -> dict:
    n, so, inv, day = credit_notes.get_note(db, ctx.tenant_id, note_id)
    return credit_note_dict(n, so, (inv, day))


@router.get("/sales-orders/{so_id}/credit-notes")
def so_credit_notes(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's credit notes, oldest first, with their lines (roadmap 1.7)."""
    return out([_note(db, ctx, n.id) for n in credit_notes.order_notes(db, ctx.tenant_id, so_id)])


@router.get("/credit-notes")
def list_credit_notes(customer_id: int | None = None, start: Annotated[date | None, Query(alias="from")] = None,
                      to: date | None = None, limit: int = Page["limit"], offset: int = Page["offset"],
                      ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The company's credit notes, newest first: of one customer, dated from..to (both included), paged."""
    return out([credit_note_dict(n, so, (inv, day)) for n, so, inv, day in
                credit_notes.list_notes(db, ctx.tenant_id, customer_id, start, to, limit, offset)])


@router.get("/credit-notes/{note_id}")
def get_credit_note(note_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """One credit note with everything its print needs: the original invoice, seller and buyer, lines and GST."""
    return out(_note(db, ctx, note_id))


@router.post("/sales-orders/{so_id}/shipment/reverse")
def reverse_shipment(so_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                     db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.ship.reverse.{so_id}",
                lambda: sales.reverse_shipment(db, ctx, so_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


@router.get("/sales-orders/{so_id}/payments")
def so_payments(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's customer payments: id (to reverse one), posting_date, amount (what it applied to this order),
    reversed, and the receipt it is (receipt_id, number; roadmap 1.6)."""
    return out(sales.payments(db, ctx.tenant_id, so_id))


@router.post("/sales-orders/{so_id}/payments/{payment_id}/reverse")
def reverse_so_payment(so_id: int, payment_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                       db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.pay.reverse.{so_id}.{payment_id}",
                lambda: sales.reverse_payment(db, ctx, so_id, payment_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


def _receipt(db: Session, ctx: Ctx):
    return lambda r: receipt_dict(r, receipts.invoice_numbers(db, ctx.tenant_id, [r]), ctx)


@router.post("/receipts", status_code=201)
def create_receipt(b: ReceiptIn, ctx: Ctx = Depends(require("finance.write")), db: Session = Depends(get_db),
                   key: str | None = Idem):
    """Money received from a customer (roadmap 1.6), applied to the invoices listed or, without a list, to their open
    invoices oldest first; the rest is their advance (2300). 201 the receipt. 409 "Allocation exceeds the invoice's
    balance" or "This receipt is dated before an invoice it pays"; 404 another customer's or company's invoice; 422 an
    invoice listed twice or allocations over the amount."""
    return _run(db, ctx, key, "receipt.create", lambda: receipts.create_receipt(
        db, ctx, b.customer_id, b.amount, b.method, b.reference, b.receipt_date,
        None if b.allocations is None else [a.model_dump() for a in b.allocations]), _receipt(db, ctx),
        b.model_dump_json(exclude_none=True))


@router.get("/receipts")
def list_receipts(customer_id: int | None = None, start: Annotated[date | None, Query(alias="from")] = None,
                  to: date | None = None, status: str | None = None, limit: int = Page["limit"],
                  offset: int = Page["offset"], ctx: Ctx = Depends(require("reports.read")),
                  db: Session = Depends(get_db)):
    """The company's customer receipts, newest first: of one customer, dated from..to (both included), posted or
    reversed, paged."""
    found = receipts.list_receipts(db, ctx.tenant_id, customer_id, start, to, status, limit, offset)
    numbers = receipts.invoice_numbers(db, ctx.tenant_id, found)
    return out([receipt_dict(r, numbers, ctx) for r in found])


@router.get("/receipts/{receipt_id}")
def get_receipt(receipt_id: int, ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """One customer receipt with its allocations."""
    return out(_receipt(db, ctx)(receipts.get_receipt(db, ctx.tenant_id, receipt_id)))


@router.post("/receipts/{receipt_id}/allocations")
def allocate_receipt(receipt_id: int, b: AllocateIn | None = None, ctx: Ctx = Depends(require("finance.write")),
                     db: Session = Depends(get_db), key: str | None = Idem):
    """Applies what the receipt keeps as an advance to the customer's invoices (those listed, or oldest first): the
    receipt as it now stands. 409 "This receipt has nothing left to allocate", "The allocations come to more than the
    receipt has left", "Allocation exceeds the invoice's balance"."""
    b = b or AllocateIn()
    return _run(db, ctx, key, f"receipt.allocate.{receipt_id}", lambda: receipts.allocate(
        db, ctx, receipt_id, None if b.allocations is None else [a.model_dump() for a in b.allocations], b.posting_date),
        _receipt(db, ctx), b.model_dump_json(exclude_none=True))


@router.post("/receipts/{receipt_id}/allocations/{allocation_id}/reverse")
def unallocate_receipt(receipt_id: int, allocation_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                       db: Session = Depends(get_db), key: str | None = Idem):
    """Takes one allocation off its invoice, back to the receipt's advance (one keyed against the wrong invoice): the
    receipt as it now stands."""
    return _run(db, ctx, key, f"receipt.unallocate.{receipt_id}.{allocation_id}",
                lambda: receipts.unallocate(db, ctx, receipt_id, allocation_id, b.reason, b.posting_date),
                _receipt(db, ctx), b.model_dump_json(exclude_none=True))


@router.post("/receipts/{receipt_id}/refunds", status_code=201)
def refund_receipt(receipt_id: int, b: RefundIn, ctx: Ctx = Depends(require("finance.write")),
                   db: Session = Depends(get_db), key: str | None = Idem):
    """Gives back part or all of the receipt's advance to the customer (roadmap 1.7): 201 the receipt as it now stands,
    its refunds listed. 409 "The refund exceeds the receipt's advance", "This receipt is reversed"; 403 the receipt's
    own author unless an admin."""
    return _run(db, ctx, key, f"receipt.refund.{receipt_id}", lambda: receipts.refund(
        db, ctx, receipt_id, b.amount, b.method, b.reference, b.reason, b.posting_date), _receipt(db, ctx),
        b.model_dump_json(exclude_none=True))


@router.post("/receipts/{receipt_id}/reverse")
def reverse_receipt(receipt_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                    db: Session = Depends(get_db), key: str | None = Idem):
    """Reverses a whole receipt (a bounced cheque): its invoices owe again what it paid, its advance is gone. The
    receipt as it now stands."""
    return _run(db, ctx, key, f"receipt.reverse.{receipt_id}",
                lambda: receipts.reverse_receipt(db, ctx, receipt_id, b.reason, b.posting_date)[0], _receipt(db, ctx),
                b.model_dump_json(exclude_none=True))


@reports.get("/receivables")
def receivables(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Invoiced orders not fully paid, with invoice and due dates and days overdue; total equals the 1100 balance;
    advances (2300) and net (total less advances), roadmap 1.6."""
    return out(sales.receivables(db, ctx.tenant_id))


@reports.get("/ar-aging")
def ar_aging(as_of: date | None = None, customer_id: int | None = None,
             fmt: Annotated[str, Query(alias="format", pattern=r"^(json|csv)$")] = "json",
             ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """AR aging as of a day (YYYY-MM-DD, the company's today by default, never after it): per customer the open
    invoices in buckets of days past due (not_due, 0_30, 31_60, 61_90, over_90), total, advances beside them and net;
    the totals equal 1100 Receivables and the advances 2300 as of that day (matches; without a customer filter),
    roadmap 1.8. format=csv: the same as a CSV download (text cells starting with = + - @ get an apostrophe)."""
    report = aging.aging(db, ctx.tenant_id, as_of, customer_id)
    if fmt == "csv":
        return Response(aging.aging_csv(report), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="ar-aging-{report["as_of"].isoformat()}.csv"'})
    return out(report)


@reports.get("/customer-advances")
def customer_advances(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """What customers' receipts keep unallocated, per customer with their receipts; total equals the 2300 balance."""
    return out(receipts.advances(db, ctx.tenant_id))
