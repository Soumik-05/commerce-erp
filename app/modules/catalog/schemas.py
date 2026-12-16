from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.types import GstRate, HsnCode, Price, QtyOrZero


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(pattern="^(raw|finished)$")
    uom: str = Field(default="pcs", max_length=10)
    reorder_level: QtyOrZero = Decimal("0")
    sale_price: Price = Decimal("0")
    gst_rate: GstRate                      # required, no default (roadmap 1.4)
    hsn_code: HsnCode | None = None


class ItemPatch(BaseModel):
    """PATCH /items/{id}: the fields to change, at least one. SKU and kind never change; hsn_code may be cleared
    (null), the others not."""
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    hsn_code: HsnCode | None = None
    gst_rate: GstRate | None = None
    sale_price: Price | None = None
    reorder_level: QtyOrZero | None = None

    @model_validator(mode="after")
    def _some(self):
        if not self.model_fields_set:
            raise ValueError("Give at least one field to change")
        nulls = [k for k in self.model_fields_set - {"hsn_code"} if getattr(self, k) is None]
        if nulls:
            raise ValueError(f"{', '.join(sorted(nulls))} cannot be empty")
        return self
