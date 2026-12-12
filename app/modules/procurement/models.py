from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, tenant_unique, tfk, utcnow


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("purchase_orders"),
                      tfk("purchase_orders", "vendor_id", "partners"),
                      Index("ix_po_tenant_status", "tenant_id", "status"),
                      Index("ix_po_vendor_approved", "tenant_id", "vendor_id", "approved_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(30))
    vendor_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    paid: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")  # supplier payments
    created_by: Mapped[int] = mapped_column(Integer)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["POLine"]] = relationship(cascade="all, delete-orphan")


class POLine(Base):
    __tablename__ = "po_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_po_qty"), CheckConstraint("unit_price >= 0", name="ck_po_price"),
                      tfk("po_lines", "po_id", "purchase_orders"), tfk("po_lines", "item_id", "items"),
                      Index("ix_po_lines_po", "po_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    po_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    received_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
