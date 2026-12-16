from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run
from app.core.schemas import PaymentIn, PostingIn, ReverseIn, posting_body

from . import service as procurement
from .schemas import BillIn, BillPreviewIn, Cycle, POIn, ReasonIn, ReceiveIn, bill_dict, po_dict, preview_dict, receipt_dict

router = APIRouter(tags=["operations"], route_class=AuthFirstRoute)
reports = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/supplier-bills")
def list_bills(status: Literal["held", "posted", "rejected", "reversed"] | None = None, limit: int = Page["limit"],
               offset: int = Page["offset"], ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    """Supplier bills of every PO, newest first, with the PO's number and the vendor's name; ?status=held is the
    approvers' queue."""
    return out([{**bill_dict(r["bill"]), "po_number": r["po_number"], "vendor": r["vendor"]}
                for r in procurement.list_bills(db, ctx.tenant_id, status, limit, offset)])


@router.get("/purchase-orders")
def list_pos(status: str | None = None, vendor_id: int | None = None, cycle: Cycle | None = None,
             limit: int = Page["limit"], offset: int = Page["offset"], ctx: Ctx = Depends(require("purchase.read")),
             db: Session = Depends(get_db)):
    """cycle: where each order is from ordering to paying (ordered ... paid, rejected, cancelled), also a filter."""
    return out([po_dict(po, c) for po, c in procurement.list_pos(db, ctx.tenant_id, status, vendor_id, limit, offset, cycle)])


@router.get("/purchase-orders/{po_id}")
def get_po(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    return out(po_dict(procurement.find_po(db, ctx.tenant_id, po_id)))


@router.post("/purchase-orders/{po_id}/payments")
def pay_po(po_id: int, b: PaymentIn, ctx: Ctx = Depends(require("finance.write")),
           db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.pay.{po_id}", lambda: procurement.pay_vendor(db, ctx, po_id, b.amount, b.posting_date),
                po_dict, b.model_dump_json(exclude_none=True))


@router.get("/purchase-orders/{po_id}/receipts")
def po_receipts(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    """The PO's goods receipts, oldest first: id (to reverse one), number, warehouse, posting_date, value, status
    (posted or reversed), who received it, and its lines."""
    return out([receipt_dict(g) for g in procurement.receipts(db, ctx.tenant_id, po_id)])


@router.post("/purchase-orders/{po_id}/receipts/{receipt_id}/reverse")
def reverse_po_receipt(po_id: int, receipt_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                       db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.receipt.reverse.{po_id}.{receipt_id}",
                lambda: procurement.reverse_receipt(db, ctx, po_id, receipt_id, b.reason, b.posting_date), po_dict,
                b.model_dump_json(exclude_none=True))


@router.post("/purchase-orders/{po_id}/bills", status_code=201)
def create_bill(po_id: int, b: BillIn, ctx: Ctx = Depends(require("finance.write")), db: Session = Depends(get_db),
                key: str | None = Idem):
    """A supplier's invoice against the PO's received lines: posted at once (Dr GRNI, Cr AP, the difference to Purchase
    Price Variance) or, with a unit price beyond the company's limits, held for approval."""
    return _run(db, ctx, key, f"po.bill.{po_id}", lambda: procurement.create_bill(
        db, ctx, po_id, b.vendor_ref, b.bill_date, b.due_date, [l.model_dump() for l in b.lines], b.posting_date),
        bill_dict, b.model_dump_json(exclude_none=True))


@router.post("/purchase-orders/{po_id}/bills/preview")
def preview_bill(po_id: int, b: BillPreviewIn, ctx: Ctx = Depends(require("finance.write")),
                 db: Session = Depends(get_db)):
    """The bill these lines would make, with its GST per line and totals and whether it would be held (roadmap 1.4);
    writes nothing."""
    return out(preview_dict(procurement.preview_bill(db, ctx, po_id, [l.model_dump() for l in b.lines])))


@router.get("/purchase-orders/{po_id}/bills")
def po_bills(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    """The PO's supplier bills, oldest first, with their lines."""
    return out([bill_dict(x) for x in procurement.bills(db, ctx.tenant_id, po_id)])


@router.post("/purchase-orders/{po_id}/bills/{bill_id}/approve")
def approve_bill(po_id: int, bill_id: int, b: PostingIn | None = None, ctx: Ctx = Depends(require("purchase.approve")),
                 db: Session = Depends(get_db), key: str | None = Idem):
    """A held bill posts (never one's own unless admin); optional body {posting_date}."""
    return _run(db, ctx, key, f"po.bill.approve.{po_id}.{bill_id}",
                lambda: procurement.approve_bill(db, ctx, po_id, bill_id, b and b.posting_date), bill_dict, posting_body(b))


@router.post("/purchase-orders/{po_id}/bills/{bill_id}/reject")
def reject_bill(po_id: int, bill_id: int, b: ReasonIn, ctx: Ctx = Depends(require("purchase.approve")),
                db: Session = Depends(get_db), key: str | None = Idem):
    """A held bill declined, with a reason: nothing posts and its quantities can be billed again."""
    return _run(db, ctx, key, f"po.bill.reject.{po_id}.{bill_id}",
                lambda: procurement.reject_bill(db, ctx, po_id, bill_id, b.reason), bill_dict, b.model_dump_json())


@router.post("/purchase-orders/{po_id}/bills/{bill_id}/reverse")
def reverse_bill(po_id: int, bill_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                 db: Session = Depends(get_db), key: str | None = Idem):
    """A posted bill undone with the exact opposite entry (its payments first); a reason is required."""
    return _run(db, ctx, key, f"po.bill.reverse.{po_id}.{bill_id}",
                lambda: procurement.reverse_bill(db, ctx, po_id, bill_id, b.reason, b.posting_date), bill_dict,
                b.model_dump_json(exclude_none=True))


@router.get("/purchase-orders/{po_id}/payments")
def po_payments(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    """The PO's supplier payments: id (to reverse one), posting_date, amount, reversed."""
    return out(procurement.payments(db, ctx.tenant_id, po_id))


@router.post("/purchase-orders/{po_id}/payments/{payment_id}/reverse")
def reverse_po_payment(po_id: int, payment_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                       db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.pay.reverse.{po_id}.{payment_id}",
                lambda: procurement.reverse_payment(db, ctx, po_id, payment_id, b.reason, b.posting_date), po_dict,
                b.model_dump_json(exclude_none=True))


@router.post("/purchase-orders/{po_id}/reject")
def reject_po(po_id: int, b: ReasonIn, ctx: Ctx = Depends(require("purchase.approve")),
              db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.reject.{po_id}", lambda: procurement.reject_po(db, ctx, po_id, b.reason),
                po_dict, b.model_dump_json())


@router.post("/purchase-orders/{po_id}/cancel")
def cancel_po(po_id: int, b: ReasonIn, ctx: Ctx = Depends(require("purchase.write")),
              db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.cancel.{po_id}", lambda: procurement.cancel_po(db, ctx, po_id, b.reason),
                po_dict, b.model_dump_json())


@router.post("/purchase-orders", status_code=201)
def create_po(b: POIn, ctx: Ctx = Depends(require("purchase.write")), db: Session = Depends(get_db),
              key: str | None = Idem):
    return _run(db, ctx, key, "po.create", lambda: procurement.create_po(
        db, ctx, b.vendor_id, [l.model_dump() for l in b.lines]), po_dict, b.model_dump_json())


@router.post("/purchase-orders/{po_id}/approve")
def approve_po(po_id: int, ctx: Ctx = Depends(require("purchase.approve")), db: Session = Depends(get_db),
               key: str | None = Idem):
    return _run(db, ctx, key, f"po.approve.{po_id}", lambda: procurement.approve_po(db, ctx, po_id), po_dict)


@router.post("/purchase-orders/{po_id}/receive")
def receive_po(po_id: int, b: ReceiveIn, ctx: Ctx = Depends(require("purchase.receive")),
               db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.receive.{po_id}", lambda: procurement.receive_po(
        db, ctx, po_id, b.warehouse_id, [l.model_dump() for l in b.lines], b.posting_date), po_dict,
        b.model_dump_json(exclude_none=True))


@reports.get("/grni")
def grni_report(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Goods received and not yet billed, per vendor, PO and line, with its total and the GRNI account's balance (equal)."""
    return out(procurement.grni_report(db, ctx.tenant_id))


@reports.get("/payables")
def payables(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """What is owed to suppliers per bill (and receipts from before bills), payments applied oldest due first, with
    due dates and days overdue; total equals the 2000 balance."""
    return out(procurement.payables(db, ctx.tenant_id))
