from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, Numeric, String,
                        UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, Money, Qty, Value, one_of, pg_check, tenant_unique, tfk, utcnow
from app.core.gst import HSN_PATTERN


PO_STATUSES = ("draft", "approved", "partially_received", "received", "rejected", "cancelled")


class PurchaseOrder(Base):
    """billed: what the supplier may be paid, from posted bills (0.2.7) and from receipts posted before bills existed
    (they credited AP; the migration counted them as billed). paid never exceeds it."""
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("purchase_orders"),
                      one_of("purchase_orders", "status", PO_STATUSES), tfk("purchase_orders", "created_by", "users"),
                      tfk("purchase_orders", "approved_by", "users"),
                      tfk("purchase_orders", "vendor_id", "partners"),
                      CheckConstraint("paid >= 0 AND paid <= billed", name="ck_purchase_orders_paid"),
                      Index("ix_po_tenant_status", "tenant_id", "status"),
                      Index("ix_po_vendor_approved", "tenant_id", "vendor_id", "approved_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(30))
    vendor_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    paid: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")  # supplier payments
    billed: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
    created_by: Mapped[int] = mapped_column(Integer)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["POLine"]] = relationship(cascade="all, delete-orphan")


class POLine(Base):
    """billed_qty: the quantity on posted and held bills, and received before bills existed; never above received_qty
    (a bill takes only received, unbilled quantity, and a receipt whose quantity is billed is not reversed)."""
    __tablename__ = "po_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_po_qty"), CheckConstraint("unit_price >= 0", name="ck_po_price"),
                      CheckConstraint("billed_qty >= 0 AND billed_qty <= received_qty", name="ck_po_lines_billed"),
                      tfk("po_lines", "po_id", "purchase_orders"), tfk("po_lines", "item_id", "items"),
                      Index("ix_po_lines_po", "po_id"), tenant_unique("po_lines"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    po_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    received_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    billed_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")


class GoodsReceipt(Base):
    """One receipt against a PO (each POST /receive): where and when it was received, its value and journal entry, and
    its lines. Reversed whole, once (status reversed); receipts made before these records existed have none.
    payable_at_receipt: posted before supplier bills (0.2.7), Dr Inventory / Cr AP, so payable without a bill (counted
    as billed); later receipts post Dr Inventory / Cr GRNI and are billed."""
    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("goods_receipts"),
                      tfk("goods_receipts", "created_by", "users"),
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
    entry_id: Mapped[int] = mapped_column(Integer)             # its journal entry (Dr Inventory / Cr GRNI)
    status: Mapped[str] = mapped_column(String(20), default="posted")
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    payable_at_receipt: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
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


LIVE_BILL = "status IN ('held', 'posted')"


class SupplierBill(Base):
    """A supplier's invoice against one PO, its lines against received PO lines (three-way match, 0.2.7). Posted at
    once when every line is within the company's price limits, else held for approval; a held bill is approved (posted)
    or rejected, a posted one reversed. vendor_ref is the supplier's invoice number as entered, vendor_ref_key the same
    in upper case without spaces, dashes, dots and slashes: one live (held or posted) bill per key and supplier.
    entry_id and entry_date (the posting date) are set when it posts; bill_date is the supplier's invoice date."""
    __tablename__ = "supplier_bills"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("supplier_bills"),
                      tfk("supplier_bills", "created_by", "users"), tfk("supplier_bills", "approved_by", "users"),
                      tfk("supplier_bills", "po_id", "purchase_orders"), tfk("supplier_bills", "vendor_id", "partners"),
                      tfk("supplier_bills", "entry_id", "journal_entries"),
                      CheckConstraint("status IN ('held', 'posted', 'rejected', 'reversed')", name="ck_supplier_bills_status"),
                      CheckConstraint("due_date >= bill_date", name="ck_supplier_bills_due_date"),
                      CheckConstraint("(entry_id IS NULL) = (status IN ('held', 'rejected'))",
                                      name="ck_supplier_bills_entry"),
                      one_of("supplier_bills", "supply", ("intra", "inter")),
                      CheckConstraint("value = net_total + tax_total AND tax_total >= 0", name="ck_supplier_bills_gross"),
                      Index("ix_supplier_bills_po", "tenant_id", "po_id"),
                      Index("ux_supplier_bills_vendor_ref", "tenant_id", "vendor_id", "vendor_ref_key", unique=True,
                            postgresql_where=text(LIVE_BILL), sqlite_where=text(LIVE_BILL)))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(30))
    po_id: Mapped[int] = mapped_column(Integer)
    vendor_id: Mapped[int] = mapped_column(Integer)
    vendor_ref: Mapped[str] = mapped_column(String(50))
    vendor_ref_key: Mapped[str] = mapped_column(String(150))   # upper case can lengthen a few characters
    bill_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20))
    value: Mapped[Decimal] = mapped_column(Money)                       # the bill amount (net + GST): owed once posted
    # GST (roadmap 1.4): the net amount (what the price variance compares), the tax (input credit, 1401-1403) and
    # whether the supplier's state is the company's (intra: CGST + SGST) or not (inter: IGST); no supply for an
    # unregistered supplier's bill or one from before 1.4 (net_total = value, tax_total = 0 for those)
    net_total: Mapped[Decimal] = mapped_column(Money)
    tax_total: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
    supply: Mapped[str | None] = mapped_column(String(5), nullable=True)
    variance: Mapped[Decimal | None] = mapped_column(Money, nullable=True)   # value minus GRNI cleared, once posted
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[int] = mapped_column(Integer)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["SupplierBillLine"]] = relationship(cascade="all, delete-orphan", order_by="SupplierBillLine.id")


class SupplierBillLine(Base):
    """What a bill charges for one PO line: quantity, unit price and value (qty x price, 2 dp); grni_value is the
    received value it cleared from GRNI when the bill posted. held_for: the price limits it broke (comma separated)."""
    __tablename__ = "supplier_bill_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_supplier_bill_lines_qty"),
                      CheckConstraint("unit_price >= 0", name="ck_supplier_bill_lines_price"),
                      UniqueConstraint("bill_id", "po_line_id"),
                      tfk("supplier_bill_lines", "bill_id", "supplier_bills"),
                      tfk("supplier_bill_lines", "po_line_id", "po_lines"),
                      tfk("supplier_bill_lines", "item_id", "items"),
                      Index("ix_supplier_bill_lines_po_line", "tenant_id", "po_line_id"),
                      CheckConstraint("(gst_rate IS NULL) = (cgst IS NULL) AND (gst_rate IS NULL) = (sgst IS NULL) AND "
                                      "(gst_rate IS NULL) = (igst IS NULL)", name="ck_supplier_bill_lines_gst"),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_supplier_bill_lines_gst_rate"),
                      CheckConstraint("cgst = sgst AND (cgst = 0 OR igst = 0) AND cgst >= 0 AND igst >= 0",
                                      name="ck_supplier_bill_lines_gst_split"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_supplier_bill_lines_hsn_code"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    bill_id: Mapped[int] = mapped_column(Integer)
    po_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    value: Mapped[Decimal] = mapped_column(Money)
    grni_value: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    held_for: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # GST (roadmap 1.4) on this line's value: the rate on the supplier's invoice, the item's HSN code, the tax; NULL on
    # lines of bills from before 1.4
    hsn_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    cgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    sgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    igst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)


# A PO's buy-to-pay cycle (roadmap 0.2.8b), derived and never stored: the one definition behind the `cycle` field of PO
# answers and the list's filter. Billed counts posted bills (and receipts from before 0.2.7, counted as billed by its
# migration), not held ones: a line is billed when what posted bills cover reaches what was received. Paid is the
# whole order: everything received, billed and paid; otherwise the furthest stage reached, "partly" when the order is
# not through it yet.
CYCLES = ("ordered", "approved", "partly_received", "received", "partly_billed", "billed", "partly_paid", "paid",
          "rejected", "cancelled")


def _cycle_expression():
    from sqlalchemy import and_, case, exists, func, or_, select   # noqa: PLC0415 (kept with the expression)
    held = (select(func.coalesce(func.sum(SupplierBillLine.qty), 0))
            .join(SupplierBill, and_(SupplierBill.tenant_id == SupplierBillLine.tenant_id,
                                     SupplierBill.id == SupplierBillLine.bill_id))
            .where(SupplierBillLine.tenant_id == POLine.tenant_id, SupplierBillLine.po_line_id == POLine.id,
                   SupplierBill.status == "held")
            .scalar_subquery())
    unbilled = exists().where(POLine.tenant_id == PurchaseOrder.tenant_id, POLine.po_id == PurchaseOrder.id,
                              POLine.received_qty > POLine.billed_qty - held)
    posted = exists().where(SupplierBill.tenant_id == PurchaseOrder.tenant_id, SupplierBill.po_id == PurchaseOrder.id,
                            SupplierBill.status == "posted")
    billed_any, received = or_(PurchaseOrder.billed > 0, posted), PurchaseOrder.status == "received"
    billed_all = and_(received, billed_any, ~unbilled)
    return case(
        (PurchaseOrder.status == "draft", "ordered"),
        (PurchaseOrder.status.in_(("approved", "rejected", "cancelled")), PurchaseOrder.status),
        (and_(billed_all, PurchaseOrder.paid == PurchaseOrder.billed), "paid"),
        (PurchaseOrder.paid > 0, "partly_paid"),
        (billed_all, "billed"),
        (billed_any, "partly_billed"),
        (received, "received"),
        else_="partly_received")


PO_CYCLE = _cycle_expression()
