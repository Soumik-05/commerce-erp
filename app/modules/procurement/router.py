from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run
from app.core.schemas import PaymentIn

from . import service as procurement
from .schemas import POIn, ReasonIn, ReceiveIn, po_dict

router = APIRouter(tags=["operations"], route_class=AuthFirstRoute)


@router.get("/purchase-orders")
def list_pos(status: str | None = None, vendor_id: int | None = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("purchase.read")),
             db: Session = Depends(get_db)):
    return out([po_dict(r) for r in procurement.list_pos(db, ctx.tenant_id, status, vendor_id, limit, offset)])


@router.get("/purchase-orders/{po_id}")
def get_po(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    return out(po_dict(procurement.find_po(db, ctx.tenant_id, po_id)))


@router.post("/purchase-orders/{po_id}/payments")
def pay_po(po_id: int, b: PaymentIn, ctx: Ctx = Depends(require("finance.write")),
           db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.pay.{po_id}", lambda: procurement.pay_vendor(db, ctx, po_id, b.amount, b.posting_date),
                po_dict, b.model_dump_json(exclude_none=True))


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
