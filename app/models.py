"""All tables carry tenant_id. Quantities use 4 dp, money 2 dp, stock value 4 dp."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (JSON, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, Numeric, String, UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

Qty = Numeric(18, 4)
Money = Numeric(18, 2)
Value = Money  # stock value is kept at 2 dp so the GL and the stock ledger always agree


Json = JSON().with_variant(JSONB(), "postgresql")


def tfk(table, col, parent):
    """Composite FK (tenant_id, col) -> parent(tenant_id, id): the database itself refuses
    a row that points at another tenant's data."""
    return ForeignKeyConstraint(["tenant_id", col], [f"{parent}.tenant_id", f"{parent}.id"],
                                name=f"fk_{table}_{col}")


def tenant_unique(table):
    return UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id")


def utcnow():
    return datetime.now(timezone.utc)


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    po_approval_threshold: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("18"))


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True)


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("tenant_id", "sku"), tenant_unique("items"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # raw | finished
    uom: Mapped[str] = mapped_column(String(10), default="pcs")
    reorder_level: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    sale_price: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))


class Partner(Base):
    __tablename__ = "partners"
    __table_args__ = (tenant_unique("partners"), Index("ix_partners_tenant_kind", "tenant_id", "kind"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # vendor | customer
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("tenant_id", "code"), tenant_unique("warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))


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
    """Append-only. Never updated or deleted; corrections are new reversing rows."""
    __tablename__ = "stock_ledger"
    __table_args__ = (Index("ix_ledger_item", "tenant_id", "item_id", "warehouse_id"),
                      Index("ix_ledger_ref", "tenant_id", "ref_type", "ref_id"),
                      tfk("stock_ledger", "item_id", "items"), tfk("stock_ledger", "warehouse_id", "warehouses"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    item_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    qty_delta: Mapped[Decimal] = mapped_column(Qty)
    value_delta: Mapped[Decimal] = mapped_column(Value)
    ref_type: Mapped[str] = mapped_column(String(20))
    ref_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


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


class ProductionOrder(Base):
    __tablename__ = "production_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tfk("production_orders", "item_id", "items"),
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


class SalesOrder(Base):
    __tablename__ = "sales_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("sales_orders"),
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


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "code"), tenant_unique("accounts"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(10))  # asset|liability|income|expense


class JournalEntry(Base):
    __tablename__ = "journal_entries"
    __table_args__ = (tenant_unique("journal_entries"), Index("ix_journal_ref", "tenant_id", "ref_type", "ref_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    ref_type: Mapped[str] = mapped_column(String(20))
    ref_id: Mapped[int] = mapped_column(Integer)
    memo: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["JournalLine"]] = relationship(cascade="all, delete-orphan")


class JournalLine(Base):
    __tablename__ = "journal_lines"
    __table_args__ = (CheckConstraint("debit >= 0 AND credit >= 0", name="ck_journal_non_negative"),
                      tfk("journal_lines", "entry_id", "journal_entries"), tfk("journal_lines", "account_id", "accounts"),
                      Index("ix_journal_lines_entry", "entry_id"), Index("ix_journal_lines_account", "account_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    entry_id: Mapped[int] = mapped_column(Integer)
    account_id: Mapped[int] = mapped_column(Integer)
    debit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))


class DocCounter(Base):
    __tablename__ = "doc_counters"
    __table_args__ = (UniqueConstraint("tenant_id", "prefix"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    prefix: Mapped[str] = mapped_column(String(10))
    last: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_entity", "tenant_id", "entity", "entity_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    detail: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("tenant_id", "scope", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(100))
    user_id: Mapped[int] = mapped_column(Integer)
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
