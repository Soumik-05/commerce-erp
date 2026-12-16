from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, Value, one_of, tenant_unique, tfk, utcnow


SO_STATUSES = ("draft", "confirmed", "partially_shipped", "shipped", "invoiced", "paid", "cancelled")
SHIPMENT_STATUSES = ("posted", "reversed")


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
    """shipped_qty: what the order's posted shipments of this line hold, never above qty (roadmap 1.3)."""
    __tablename__ = "so_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_so_qty"), tfk("so_lines", "so_id", "sales_orders"),
                      CheckConstraint("shipped_qty >= 0 AND shipped_qty <= qty", name="ck_so_lines_shipped"),
                      tfk("so_lines", "item_id", "items"), Index("ix_so_lines_so", "so_id"), tenant_unique("so_lines"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    so_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    shipped_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")


class Shipment(Base):
    """One shipment of a sales order (roadmap 1.3): where from and when, its cost of goods sold (value) and the journal
    entry that posted it (Dr 5000 / Cr 1200), and its lines. Its postings keep the order's refs (SO_SHIP, the order's
    id), as goods receipts keep their PO's: the shipment points at them (entry_id, each line's ledger_id). Reversed
    whole, once (status reversed). Numbered per company and financial year: SH-2026-27-00001."""
    __tablename__ = "shipments"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("shipments"),
                      one_of("shipments", "status", SHIPMENT_STATUSES),
                      CheckConstraint("value >= 0", name="ck_shipments_value"),
                      tfk("shipments", "so_id", "sales_orders"), tfk("shipments", "warehouse_id", "warehouses"),
                      tfk("shipments", "entry_id", "journal_entries"), tfk("shipments", "created_by", "users"),
                      UniqueConstraint("entry_id", name="uq_shipments_entry_id"),
                      Index("ix_shipments_so", "tenant_id", "so_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(30))
    so_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)             # its business date
    value: Mapped[Decimal] = mapped_column(Value)              # cost of goods sold
    entry_id: Mapped[int] = mapped_column(Integer)             # its journal entry
    status: Mapped[str] = mapped_column(String(20), default="posted")
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["ShipmentLine"]] = relationship(cascade="all, delete-orphan", order_by="ShipmentLine.id")


class ShipmentLine(Base):
    """What one shipment shipped of one order line, the cost it left stock with, and the stock movement that issued it."""
    __tablename__ = "shipment_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_shipment_lines_qty"),
                      CheckConstraint("value >= 0", name="ck_shipment_lines_value"),
                      UniqueConstraint("shipment_id", "so_line_id"),
                      UniqueConstraint("ledger_id", name="uq_shipment_lines_ledger_id"),
                      tfk("shipment_lines", "shipment_id", "shipments"), tfk("shipment_lines", "so_line_id", "so_lines"),
                      tfk("shipment_lines", "item_id", "items"), tfk("shipment_lines", "ledger_id", "stock_ledger"),
                      Index("ix_shipment_lines_so_line", "tenant_id", "so_line_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    shipment_id: Mapped[int] = mapped_column(Integer)
    so_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    value: Mapped[Decimal] = mapped_column(Value)
    ledger_id: Mapped[int] = mapped_column(Integer)
