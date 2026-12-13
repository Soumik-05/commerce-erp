from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, Value, tenant_unique, tfk, utcnow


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
                      Index("ix_po_lines_po", "po_id"), tenant_unique("po_lines"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    po_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    received_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))


class GoodsReceipt(Base):
    """One receipt against a PO (each POST /receive): where and when it was received, its value and journal entry, and
    its lines. Reversed whole, once (status reversed); receipts made before these records existed have none."""
    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("goods_receipts"),
                      tfk("goods_receipts", "po_id", "purchase_orders"), tfk("goods_receipts", "warehouse_id", "warehouses"),
                      tfk("goods_receipts", "entry_id", "journal_entries"),
                      CheckConstraint("status IN ('posted', 'reversed')", name="ck_goods_receipts_status"),
                      Index("ix_goods_receipts_po", "tenant_id", "po_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(30))
    po_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)             # its business date
    value: Mapped[Decimal] = mapped_column(Value)
    entry_id: Mapped[int] = mapped_column(Integer)             # its journal entry (Dr Inventory / Cr Payables)
    status: Mapped[str] = mapped_column(String(20), default="posted")
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["GoodsReceiptLine"]] = relationship(cascade="all, delete-orphan",
                                                           order_by="GoodsReceiptLine.id")


class GoodsReceiptLine(Base):
    """What one receipt received of one PO line, its value, and the stock movement that received it."""
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_goods_receipt_lines_qty"),
                      tfk("goods_receipt_lines", "receipt_id", "goods_receipts"),
                      tfk("goods_receipt_lines", "po_line_id", "po_lines"),
                      tfk("goods_receipt_lines", "item_id", "items"),
                      tfk("goods_receipt_lines", "ledger_id", "stock_ledger"),
                      Index("ix_goods_receipt_lines_receipt", "receipt_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    receipt_id: Mapped[int] = mapped_column(Integer)
    po_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    value: Mapped[Decimal] = mapped_column(Value)
    ledger_id: Mapped[int] = mapped_column(Integer)
