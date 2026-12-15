from decimal import Decimal

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Money, Qty, one_of, tenant_unique


ITEM_KINDS = ("raw", "finished")


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("tenant_id", "sku"), tenant_unique("items"), one_of("items", "kind", ITEM_KINDS))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # raw | finished
    uom: Mapped[str] = mapped_column(String(10), default="pcs")
    reorder_level: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    sale_price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
