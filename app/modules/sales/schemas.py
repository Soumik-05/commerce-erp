from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.schemas import Line


class SOIn(BaseModel):
    customer_id: int
    warehouse_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


class SOCancelIn(BaseModel):
    """Why the order is cancelled (kept in the audit log)."""
    reason: str = Field(min_length=3, max_length=500)


CENT = Decimal("0.01")


def so_dict(so):
    """total: net plus GST; due: total less what has been paid (a payment is taken once the order is invoiced). Money
    to the cent (a new order's paid is the default 0 until it is read back)."""
    total, paid = (so.net_total + so.tax_total).quantize(CENT), so.paid.quantize(CENT)
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "warehouse_id": so.warehouse_id,
            "status": so.status, "net_total": so.net_total, "tax_total": so.tax_total, "total": total, "paid": paid,
            "due": total - paid,
            "lines": [{"item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price} for l in so.lines]}


def shipment_dict(s):
    """A shipment: number, warehouse, posting date, cost of goods sold (value), status (posted or reversed), who posted
    it, and its lines (the order line each ships, qty and the cost it left stock with)."""
    return {"id": s.id, "number": s.number, "so_id": s.so_id, "warehouse_id": s.warehouse_id,
            "posting_date": s.entry_date, "value": s.value, "status": s.status, "created_by": s.created_by,
            "lines": [{"id": l.id, "so_line_id": l.so_line_id, "item_id": l.item_id, "qty": l.qty, "value": l.value}
                      for l in s.lines]}
