from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Qty, Value, one_of, tenant_unique, tfk, utcnow


# What a stock movement records (ref_type, with ref_id the document); a new kind adds its value by migration.
STOCK_REF_TYPES = ("OPENING", "PO_RECEIPT", "MO_CONSUME", "MO_OUTPUT", "SO_SHIP")


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("tenant_id", "code"), tenant_unique("warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))


class StockBalance(Base):
    """Materialised running balance (fast reads + row to lock). Ledger is the source of truth."""
    __tablename__ = "stock_balances"
    __table_args__ = (UniqueConstraint("tenant_id", "item_id", "warehouse_id"),
                      CheckConstraint("qty >= 0", name="ck_stock_non_negative"),
                      tfk("stock_balances", "item_id", "items"), tfk("stock_balances", "warehouse_id", "warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    value: Mapped[Decimal] = mapped_column(Value, default=Decimal("0"))


class StockLedger(Base):
    """Append-only. Never updated or deleted; corrections are new reversing rows: a reversal row is the exact opposite of
    the row it reverses (reverses_id), at most one per row, never of another reversal (database triggers check it)."""
    __tablename__ = "stock_ledger"
    __table_args__ = (Index("ix_ledger_item", "tenant_id", "item_id", "warehouse_id", "entry_date"),
                      one_of("stock_ledger", "ref_type", STOCK_REF_TYPES), tfk("stock_ledger", "user_id", "users"),
                      Index("ix_ledger_ref", "tenant_id", "ref_type", "ref_id"), tenant_unique("stock_ledger"),
                      tfk("stock_ledger", "item_id", "items"), tfk("stock_ledger", "warehouse_id", "warehouses"),
                      tfk("stock_ledger", "reverses_id", "stock_ledger"),
                      UniqueConstraint("reverses_id", name="uq_stock_ledger_reverses_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty_delta: Mapped[Decimal] = mapped_column(Qty)
    value_delta: Mapped[Decimal] = mapped_column(Value)
    ref_type: Mapped[str] = mapped_column(String(20))
    ref_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)   # business date of the posting (finance's, so books and stock agree)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reverses_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # the row this one reverses
