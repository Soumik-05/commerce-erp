from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run
from app.core.schemas import PaymentIn, PostingIn, ReverseIn, posting_body

from . import service as sales
from .schemas import ShipmentIn, SOCancelIn, SOIn, invoice_dict, shipment_dict, so_dict

router = APIRouter(tags=["operations"], route_class=AuthFirstRoute)
reports = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/sales-orders")
def list_sos(status: str | None = None, customer_id: int | None = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("sales.read")),
             db: Session = Depends(get_db)):
    return out([so_dict(r) for r in sales.list_sos(db, ctx.tenant_id, status, customer_id, limit, offset)])


@router.get("/sales-orders/{so_id}")
def get_so(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    return out(so_dict(sales.find_so(db, ctx.tenant_id, so_id)))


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
    lines."""
    found = sales.shipments(db, ctx.tenant_id, so_id)
    invoiced = sales.shipment_invoices(db, ctx.tenant_id, [s.id for s in found])
    return out([shipment_dict(s, invoiced.get(s.id)) for s in found])


@router.get("/sales-orders/{so_id}/invoices")
def so_invoices(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's tax invoices, oldest first, with their lines (roadmap 1.5)."""
    return out([invoice_dict(i) for i in sales.invoices(db, ctx.tenant_id, so_id)])


@router.get("/invoices")
def list_invoices(customer_id: int | None = None, start: Annotated[date | None, Query(alias="from")] = None,
                  to: date | None = None, limit: int = Page["limit"], offset: int = Page["offset"],
                  ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The company's tax invoices, newest first: of one customer, dated from..to (both included), paged."""
    return out([invoice_dict(i, n) for i, n in sales.list_invoices(db, ctx.tenant_id, customer_id, start, to, limit, offset)])


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """One tax invoice with everything its print needs: seller and buyer as they were, lines and GST (roadmap 1.5)."""
    return out(invoice_dict(*sales.get_invoice(db, ctx.tenant_id, invoice_id)))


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


@router.post("/sales-orders/{so_id}/shipment/reverse")
def reverse_shipment(so_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                     db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.ship.reverse.{so_id}",
                lambda: sales.reverse_shipment(db, ctx, so_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


@router.get("/sales-orders/{so_id}/payments")
def so_payments(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    """The order's customer payments: id (to reverse one), posting_date, amount, reversed."""
    return out(sales.payments(db, ctx.tenant_id, so_id))


@router.post("/sales-orders/{so_id}/payments/{payment_id}/reverse")
def reverse_so_payment(so_id: int, payment_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                       db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.pay.reverse.{so_id}.{payment_id}",
                lambda: sales.reverse_payment(db, ctx, so_id, payment_id, b.reason, b.posting_date), so_dict,
                b.model_dump_json(exclude_none=True))


@reports.get("/receivables")
def receivables(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Invoiced orders not fully paid, with invoice and due dates and days overdue; total equals the 1100 balance."""
    return out(sales.receivables(db, ctx.tenant_id))
