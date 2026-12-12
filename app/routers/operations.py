
from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..db import get_db
from ..deps import Ctx, require
from ..errors import DomainError
from ..models import ProductionOrder, PurchaseOrder, SalesOrder
from ..services import procurement, production, sales
from ..services.core import run_idempotent
from ..types import Amount, Price, Qty
from .common import mo_dict, out, po_dict, so_dict

router = APIRouter(tags=["operations"])
Idem = Header(default=None, alias="Idempotency-Key", max_length=100)


class Line(BaseModel):
    item_id: int
    qty: Qty
    unit_price: Price


class POIn(BaseModel):
    vendor_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


class Receipt(BaseModel):
    line_id: int
    qty: Qty


class ReceiveIn(BaseModel):
    warehouse_id: int
    lines: list[Receipt] = Field(min_length=1, max_length=settings.max_lines)


class MOIn(BaseModel):
    item_id: int
    warehouse_id: int
    qty: Qty


class SOIn(BaseModel):
    customer_id: int
    warehouse_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class PaymentIn(BaseModel):
    amount: Amount


def _run(db, ctx, key, scope, fn, render, body=""):
    return run_idempotent(db, ctx, key, scope, body, lambda: out(render(fn())))


def _list(db, ctx, model, render, status, limit, offset, **filters):
    q = select(model).where(model.tenant_id == ctx.tenant_id)
    if status:
        q = q.where(model.status == status)
    for col, val in filters.items():
        if val is not None:
            q = q.where(getattr(model, col) == val)
    if hasattr(model, "lines"):
        q = q.options(selectinload(model.lines))
    return out([render(r) for r in db.scalars(q.order_by(model.id.desc()).limit(limit).offset(offset))])


def _one(db, ctx, model, render, obj_id, what):
    q = select(model).where(model.id == obj_id, model.tenant_id == ctx.tenant_id)
    if hasattr(model, "lines"):
        q = q.options(selectinload(model.lines))
    row = db.scalar(q)
    if not row:
        raise DomainError(404, f"{what} not found")
    return out(render(row))


Page = dict(limit=Query(50, ge=1, le=200), offset=Query(0, ge=0))


# ---- procurement
@router.get("/purchase-orders")
def list_pos(status: str | None = None, vendor_id: int | None = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("purchase.read")),
             db: Session = Depends(get_db)):
    return _list(db, ctx, PurchaseOrder, po_dict, status, limit, offset, vendor_id=vendor_id)


@router.get("/purchase-orders/{po_id}")
def get_po(po_id: int, ctx: Ctx = Depends(require("purchase.read")), db: Session = Depends(get_db)):
    return _one(db, ctx, PurchaseOrder, po_dict, po_id, "Purchase order")


@router.post("/purchase-orders/{po_id}/payments")
def pay_po(po_id: int, b: PaymentIn, ctx: Ctx = Depends(require("finance.write")),
           db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.pay.{po_id}", lambda: procurement.pay_vendor(db, ctx, po_id, b.amount),
                po_dict, b.model_dump_json())


@router.post("/purchase-orders/{po_id}/reject")
def reject_po(po_id: int, b: ReasonIn, ctx: Ctx = Depends(require("purchase.write")),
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
def approve_po(po_id: int, ctx: Ctx = Depends(require("purchase.write")), db: Session = Depends(get_db),
               key: str | None = Idem):
    return _run(db, ctx, key, f"po.approve.{po_id}", lambda: procurement.approve_po(db, ctx, po_id), po_dict)


@router.post("/purchase-orders/{po_id}/receive")
def receive_po(po_id: int, b: ReceiveIn, ctx: Ctx = Depends(require("purchase.receive")),
               db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"po.receive.{po_id}", lambda: procurement.receive_po(
        db, ctx, po_id, b.warehouse_id, [l.model_dump() for l in b.lines]), po_dict, b.model_dump_json())


# ---- production
@router.get("/production-orders")
def list_mos(status: str | None = None, limit: int = Page["limit"], offset: int = Page["offset"],
             ctx: Ctx = Depends(require("production.read")), db: Session = Depends(get_db)):
    return _list(db, ctx, ProductionOrder, mo_dict, status, limit, offset)


@router.get("/production-orders/{order_id}")
def get_mo(order_id: int, ctx: Ctx = Depends(require("production.read")), db: Session = Depends(get_db)):
    return _one(db, ctx, ProductionOrder, mo_dict, order_id, "Production order")


@router.post("/production-orders", status_code=201)
def create_mo(b: MOIn, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db)):
    o = production.create_order(db, ctx, b.item_id, b.warehouse_id, b.qty)
    db.commit()
    return out(mo_dict(o))


@router.get("/production-orders/{order_id}/requirements")
def mo_requirements(order_id: int, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db)):
    return out(production.requirements(db, ctx, production.get_order(db, ctx, order_id, lock=False)))


@router.post("/production-orders/{order_id}/release")
def release_mo(order_id: int, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db)):
    o = production.release(db, ctx, order_id)
    db.commit()
    return out(mo_dict(o))


@router.post("/production-orders/{order_id}/complete")
def complete_mo(order_id: int, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db),
                key: str | None = Idem):
    return _run(db, ctx, key, f"mo.complete.{order_id}", lambda: production.complete(db, ctx, order_id), mo_dict)


# ---- sales
@router.get("/sales-orders")
def list_sos(status: str | None = None, customer_id: int | None = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("sales.read")),
             db: Session = Depends(get_db)):
    return _list(db, ctx, SalesOrder, so_dict, status, limit, offset, customer_id=customer_id)


@router.get("/sales-orders/{so_id}")
def get_so(so_id: int, ctx: Ctx = Depends(require("sales.read")), db: Session = Depends(get_db)):
    return _one(db, ctx, SalesOrder, so_dict, so_id, "Sales order")


@router.post("/sales-orders", status_code=201)
def create_so(b: SOIn, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db),
              key: str | None = Idem):
    return _run(db, ctx, key, "so.create", lambda: sales.create_so(
        db, ctx, b.customer_id, b.warehouse_id, [l.model_dump() for l in b.lines]), so_dict, b.model_dump_json())


@router.post("/sales-orders/{so_id}/confirm")
def confirm_so(so_id: int, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db)):
    so = sales.confirm(db, ctx, so_id)
    db.commit()
    return out(so_dict(so))


@router.post("/sales-orders/{so_id}/ship")
def ship_so(so_id: int, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db),
            key: str | None = Idem):
    return _run(db, ctx, key, f"so.ship.{so_id}", lambda: sales.ship(db, ctx, so_id), so_dict)


@router.post("/sales-orders/{so_id}/invoice")
def invoice_so(so_id: int, ctx: Ctx = Depends(require("sales.write")), db: Session = Depends(get_db),
               key: str | None = Idem):
    return _run(db, ctx, key, f"so.invoice.{so_id}", lambda: sales.invoice(db, ctx, so_id), so_dict)


@router.post("/sales-orders/{so_id}/payments")
def pay_so(so_id: int, b: PaymentIn, ctx: Ctx = Depends(require("finance.write")),
           db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"so.pay.{so_id}", lambda: sales.receive_payment(db, ctx, so_id, b.amount), so_dict, b.model_dump_json())
