from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Money, Qty, one_of, pg_check, tenant_unique
from app.core.gst import HSN_PATTERN


ITEM_KINDS = ("raw", "finished")


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("tenant_id", "sku"), tenant_unique("items"), one_of("items", "kind", ITEM_KINDS),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_items_gst_rate"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_items_hsn_code"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # raw | finished
    uom: Mapped[str] = mapped_column(String(10), default="pcs")
    reorder_level: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    sale_price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    # GST (roadmap 1.4): the rate new documents charge (0 to 40 %, data, no slab hard-coded; each document line keeps the
    # rate it was computed with) and the HSN code (4, 6 or 8 digits, optional), copied onto document lines.
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    hsn_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
