from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, one_of, tenant_unique, tfk, utcnow


SO_STATUSES = ("draft", "confirmed", "shipped", "invoiced", "paid", "cancelled")


class SalesOrder(Base):
    __tablename__ = "sales_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("sales_orders"),
                      one_of("sales_orders", "status", SO_STATUSES),
                      tfk("sales_orders", "customer_id", "partners"), tfk("sales_orders", "warehouse_id", "warehouses"),
                      Index("ix_so_tenant_status", "tenant_id", "status"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    net_total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    tax_total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    paid: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["SOLine"]] = relationship(cascade="all, delete-orphan")


class SOLine(Base):
    __tablename__ = "so_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_so_qty"), tfk("so_lines", "so_id", "sales_orders"),
                      tfk("so_lines", "item_id", "items"), Index("ix_so_lines_so", "so_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    so_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
