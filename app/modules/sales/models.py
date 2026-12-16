from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, Value, gst_state_check, one_of, pg_check, tenant_unique, tfk, utcnow
from app.core.gst import GSTIN_PATTERN, HSN_PATTERN


SO_STATUSES = ("draft", "confirmed", "partially_shipped", "shipped", "invoiced", "paid", "cancelled")
SHIPMENT_STATUSES = ("posted", "reversed")
TAX_MODES = ("flat", "line")          # flat: before 1.4, one rate on the order total (posted to 2100); line: per line
PRICE_BASES = ("exclusive", "inclusive")   # inclusive: marketplaces and MRP, Phase 2 (the code writes exclusive now)
SUPPLIES = ("intra", "inter")


class SalesOrder(Base):
    __tablename__ = "sales_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("sales_orders"),
                      one_of("sales_orders", "status", SO_STATUSES), one_of("sales_orders", "tax_mode", TAX_MODES),
                      one_of("sales_orders", "price_basis", PRICE_BASES), one_of("sales_orders", "supply", SUPPLIES),
                      gst_state_check("sales_orders", "place_of_supply"),
                      pg_check(f"customer_gstin ~ '{GSTIN_PATTERN}'", "ck_sales_orders_customer_gstin"),
                      CheckConstraint("(tax_mode = 'flat') = (place_of_supply IS NULL) AND "
                                      "(place_of_supply IS NULL) = (supply IS NULL)", name="ck_sales_orders_gst"),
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
    # GST (roadmap 1.4), frozen when the order is made: the place of supply (a GST state code: the customer's, or the
    # ship-to state the request gave), intra (CGST + SGST) or inter (IGST) against the company's state, prices exclusive
    # of GST, and the tax mode. A row written without one (by hand, or before 1.4) is flat.
    place_of_supply: Mapped[str | None] = mapped_column(String(2), nullable=True)
    supply: Mapped[str | None] = mapped_column(String(5), nullable=True)
    price_basis: Mapped[str] = mapped_column(String(10), default="exclusive", server_default="exclusive")
    tax_mode: Mapped[str] = mapped_column(String(4), default="line", server_default="flat")
    # the customer's GSTIN when the order was made: B2B with it, B2C (a consumer) without (roadmap 1.4)
    customer_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    lines: Mapped[list["SOLine"]] = relationship(cascade="all, delete-orphan")


class SOLine(Base):
    """shipped_qty: what the order's posted shipments of this line hold, never above qty (roadmap 1.3)."""
    __tablename__ = "so_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_so_qty"), tfk("so_lines", "so_id", "sales_orders"),
                      CheckConstraint("shipped_qty >= 0 AND shipped_qty <= qty", name="ck_so_lines_shipped"),
                      tfk("so_lines", "item_id", "items"), Index("ix_so_lines_so", "so_id"), tenant_unique("so_lines"),
                      CheckConstraint("(gst_rate IS NULL) = (taxable_value IS NULL) AND (gst_rate IS NULL) = (cgst IS NULL) "
                                      "AND (gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL)",
                                      name="ck_so_lines_gst"),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_so_lines_gst_rate"),
                      CheckConstraint("cgst = sgst AND (cgst = 0 OR igst = 0) AND cgst >= 0 AND igst >= 0",
                                      name="ck_so_lines_gst_split"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_so_lines_hsn_code"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    so_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    shipped_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
    # GST (roadmap 1.4), frozen at the order's creation: the item's HSN code and rate then, the taxable value (qty x
    # price to the paisa) and the tax (app.core.gst.line_tax). NULL on a flat order's lines (before 1.4).
    hsn_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    taxable_value: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    cgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    sgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    igst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)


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
