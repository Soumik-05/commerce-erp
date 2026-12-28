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


def mo_dict(o, can_reverse: bool | None = None):
    """warehouse_id: where its materials come from and its output goes. Quantity to 4 places and cost to the cent, as
    stored, also in the answer that creates the order. can_reverse (roadmap 1.11, in the GET answers): completed, and
    this user may reverse what its completion posted."""
    return {**({"can_reverse": can_reverse} if can_reverse is not None else {}),
            "id": o.id, "number": o.number, "item_id": o.item_id, "warehouse_id": o.warehouse_id,
            "qty": o.qty.quantize(Decimal("0.0001")), "status": o.status, "cost": o.cost.quantize(Decimal("0.01"))}
