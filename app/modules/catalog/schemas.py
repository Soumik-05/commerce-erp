from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.types import Price, QtyOrZero


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(pattern="^(raw|finished)$")
    uom: str = Field(default="pcs", max_length=10)
    reorder_level: QtyOrZero = Decimal("0")
    sale_price: Price = Decimal("0")
