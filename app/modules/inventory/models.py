from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Qty, Value, one_of, tenant_unique, tfk, utcnow


# What a stock movement records (ref_type, with ref_id the document); a new kind adds its value by migration.
STOCK_REF_TYPES = ("OPENING", "PO_RECEIPT", "MO_CONSUME", "MO_OUTPUT", "SO_SHIP", "SO_RETURN", "VENDOR_RETURN")
# Stock reservations (roadmap 1.1): what a row does, and which documents reserve (ref_type, with ref_id and line_id).
RESERVATION_KINDS = ("RESERVE", "RELEASE", "CONSUME")
RESERVATION_REF_TYPES = ("SO",)


class Warehouse(Base):
    """sellable (roadmap 1.7): whether its stock is for sale. Stock in a warehouse that is not (a returns quarantine)
    is never ordered, reserved or shipped; it may still be received, made or returned into."""
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("tenant_id", "code"), tenant_unique("warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    sellable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class StockBalance(Base):
    """Materialised running balance (fast reads + row to lock). Ledger is the source of truth; for reserved, the
    reservations are. Available = qty - reserved, never below 0 (ck_stock_reserved)."""
    __tablename__ = "stock_balances"
    __table_args__ = (UniqueConstraint("tenant_id", "item_id", "warehouse_id"),
                      CheckConstraint("qty >= 0", name="ck_stock_non_negative"),
                      CheckConstraint("reserved >= 0 AND reserved <= qty", name="ck_stock_reserved"),
                      tfk("stock_balances", "item_id", "items"), tfk("stock_balances", "warehouse_id", "warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    value: Mapped[Decimal] = mapped_column(Value, default=Decimal("0"))
    reserved: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")   # sum of the reservations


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


class StockReservation(Base):
    """Append-only, like the stock ledger (roadmap 1.1): stock held for a document's line at a warehouse. RESERVE rows
    add (qty_delta > 0); RELEASE (the document gave it up) and CONSUME (it shipped) take away (< 0). A line's
    reservation is the sum of its rows, never below 0 (a database trigger checks it); stock_balances.reserved is the
    sum per item and warehouse. ref_id and line_id name the document and its line, as stock_ledger's refs do."""
    __tablename__ = "stock_reservations"
    __table_args__ = (one_of("stock_reservations", "kind", RESERVATION_KINDS),
                      one_of("stock_reservations", "ref_type", RESERVATION_REF_TYPES),
                      CheckConstraint("qty_delta <> 0", name="ck_stock_reservations_qty"),
                      CheckConstraint("(kind = 'RESERVE') = (qty_delta > 0)", name="ck_stock_reservations_sign"),
                      tfk("stock_reservations", "item_id", "items"), tfk("stock_reservations", "warehouse_id", "warehouses"),
                      tfk("stock_reservations", "user_id", "users"),
                      Index("ix_stock_reservations_ref", "tenant_id", "ref_type", "ref_id", "line_id"),
                      Index("ix_stock_reservations_item", "tenant_id", "item_id", "warehouse_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty_delta: Mapped[Decimal] = mapped_column(Qty)
    kind: Mapped[str] = mapped_column(String(10))
    ref_type: Mapped[str] = mapped_column(String(20))
    ref_id: Mapped[int] = mapped_column(Integer)
    line_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
