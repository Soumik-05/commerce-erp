from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Qty, Value, one_of, tenant_unique, tfk, utcnow


class BOM(Base):
    __tablename__ = "boms"
    __table_args__ = (UniqueConstraint("tenant_id", "item_id"), tenant_unique("boms"), tfk("boms", "item_id", "items"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    item_id: Mapped[int] = mapped_column(Integer)
    output_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("1"))
    lines: Mapped[list["BOMLine"]] = relationship(cascade="all, delete-orphan")


class BOMLine(Base):
    __tablename__ = "bom_lines"
    __table_args__ = (tfk("bom_lines", "bom_id", "boms"), tfk("bom_lines", "component_id", "items"),
                      Index("ix_bom_lines_bom", "bom_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    bom_id: Mapped[int] = mapped_column(Integer)
    component_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)


MO_STATUSES = ("draft", "released", "completed")


class ProductionOrder(Base):
    __tablename__ = "production_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tfk("production_orders", "item_id", "items"),
                      one_of("production_orders", "status", MO_STATUSES),
                      tfk("production_orders", "warehouse_id", "warehouses"),
                      Index("ix_mo_tenant_status", "tenant_id", "status"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(30))
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    cost: Mapped[Decimal] = mapped_column(Value, default=Decimal("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
