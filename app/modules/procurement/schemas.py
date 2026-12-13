from datetime import date

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.schemas import Line
from app.core.types import Qty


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


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


def po_dict(po):
    return {"id": po.id, "number": po.number, "vendor_id": po.vendor_id, "status": po.status,
            "total": po.total, "paid": po.paid, "created_by": po.created_by, "approved_by": po.approved_by,
            "approved_at": po.approved_at, "lines": [{"id": l.id, "item_id": l.item_id, "qty": l.qty,
            "unit_price": l.unit_price, "received_qty": l.received_qty} for l in po.lines]}


def receipt_dict(g):
    return {"id": g.id, "number": g.number, "warehouse_id": g.warehouse_id, "posting_date": g.entry_date,
            "value": g.value, "status": g.status, "created_by": g.created_by,
            "lines": [{"po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "value": l.value} for l in g.lines]}
