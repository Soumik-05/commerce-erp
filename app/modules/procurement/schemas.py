from datetime import date
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import object_session

from app.core.config import settings
from app.core.schemas import Line
from app.core.types import Price, Qty

from .models import CYCLES, PO_CYCLE, PurchaseOrder

Cycle = Literal[CYCLES]   # the list filter's values: exactly the cycles the expression gives


class POIn(BaseModel):
    vendor_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


class Receipt(BaseModel):
    line_id: int
    qty: Qty


class ReceiveIn(BaseModel):
    warehouse_id: int
    lines: list[Receipt] = Field(min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None   # business date; default the company's today, never later


class BillLine(BaseModel):
    line_id: int
    qty: Qty
    unit_price: Price


class BillIn(BaseModel):
    vendor_ref: str = Field(min_length=1, max_length=50)   # the supplier's invoice number, as on the invoice
    bill_date: date                                         # the supplier's invoice date, not in the future
    due_date: date | None = None                            # default: bill_date plus the supplier's payment terms
    lines: list[BillLine] = Field(min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None                        # when it posts at once; default the company's today


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


def po_cycle(po) -> str:
    """The PO's cycle as it stands now, changes not yet committed included (the query flushes them first)."""
    return object_session(po).scalar(select(PO_CYCLE).where(PurchaseOrder.tenant_id == po.tenant_id,
                                                            PurchaseOrder.id == po.id))


def po_dict(po, cycle: str | None = None):
    """cycle: the PO's cycle when the caller read it with the PO (a list), otherwise it is read now."""
    return {"id": po.id, "number": po.number, "vendor_id": po.vendor_id, "status": po.status,
            "cycle": cycle or po_cycle(po),
            "total": po.total, "billed": po.billed, "paid": po.paid, "created_by": po.created_by,
            "approved_by": po.approved_by, "approved_at": po.approved_at, "lines": [
                {"id": l.id, "item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price,
                 "received_qty": l.received_qty, "billed_qty": l.billed_qty} for l in po.lines]}


def receipt_dict(g):
    return {"id": g.id, "number": g.number, "warehouse_id": g.warehouse_id, "posting_date": g.entry_date,
            "value": g.value, "status": g.status, "created_by": g.created_by, "payable_at_receipt": g.payable_at_receipt,
            "lines": [{"po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "value": l.value} for l in g.lines]}


def bill_dict(b):
    return {"id": b.id, "number": b.number, "po_id": b.po_id, "vendor_id": b.vendor_id, "vendor_ref": b.vendor_ref,
            "bill_date": b.bill_date, "due_date": b.due_date, "status": b.status, "value": b.value,
            "variance": b.variance, "posting_date": b.entry_date, "created_by": b.created_by,
            "approved_by": b.approved_by, "lines": [
                {"po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price,
                 "value": l.value, "grni_value": l.grni_value, "held_for": l.held_for.split(",") if l.held_for else []}
                for l in b.lines]}
