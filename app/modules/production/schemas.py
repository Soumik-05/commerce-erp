from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.types import Qty


class BOMLineIn(BaseModel):
    component_id: int
    qty: Qty


class BOMIn(BaseModel):
    item_id: int
    output_qty: Qty = Decimal("1")
    lines: list[BOMLineIn] = Field(min_length=1, max_length=100)


class MOIn(BaseModel):
    item_id: int
    warehouse_id: int
    qty: Qty


def mo_dict(o):
    return {"id": o.id, "number": o.number, "item_id": o.item_id, "qty": o.qty,
            "status": o.status, "cost": o.cost}
