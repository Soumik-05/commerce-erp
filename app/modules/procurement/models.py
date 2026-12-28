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
    (they credited AP; the migration counted them as billed). paid: what supplier payments apply to its documents
    (roadmap 1.10: their allocations, less what was taken off again). debited: what debit notes (roadmap 1.9) took off
    its bills, in full; advanced: the part of that they took back from payments already applied to those bills (to the
    payments' advance, 1500 Supplier Advances). paid + debited never exceeds billed."""
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("purchase_orders"),
                      one_of("purchase_orders", "status", PO_STATUSES), tfk("purchase_orders", "created_by", "users"),
                      tfk("purchase_orders", "approved_by", "users"),
                      tfk("purchase_orders", "vendor_id", "partners"),
                      CheckConstraint("paid >= 0 AND paid <= billed", name="ck_purchase_orders_paid"),
                      pg_check("debited >= 0 AND advanced >= 0 AND paid + debited <= billed",
                               name="ck_purchase_orders_debited"),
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
    debited: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")    # debit notes, off AP
    advanced: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")   # beyond it, to 1500
    created_by: Mapped[int] = mapped_column(Integer)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["POLine"]] = relationship(cascade="all, delete-orphan")


class POLine(Base):
    """billed_qty: the quantity on posted and held bills, and received before bills existed; never above received_qty
    (a bill takes only received, unbilled quantity, and a receipt whose quantity is billed is not reversed).
    returned_qty (roadmap 1.9): sent back to the supplier by posted returns; debited_qty: the part of it that was billed,
    taken off its bills by debit notes. What may still be billed: received - returned - (billed - debited)."""
    __tablename__ = "po_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_po_qty"), CheckConstraint("unit_price >= 0", name="ck_po_price"),
                      CheckConstraint("billed_qty >= 0 AND billed_qty <= received_qty", name="ck_po_lines_billed"),
                      CheckConstraint("returned_qty >= 0 AND returned_qty <= received_qty AND debited_qty >= 0 AND "
                                      "debited_qty <= returned_qty AND debited_qty <= billed_qty",
                                      name="ck_po_lines_returned"),
                      pg_check("billed_qty - debited_qty <= received_qty - returned_qty", name="ck_po_lines_billable"),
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
    returned_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
    debited_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")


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
                      Index("ix_goods_receipt_lines_receipt", "receipt_id"), tenant_unique("goods_receipt_lines"))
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
                      pg_check("value = net_total + tax_total AND tax_total >= 0", name="ck_supplier_bills_gross"),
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
    received value it cleared from GRNI when the bill posted. held_for: the price limits it broke (comma separated).
    debited_qty (roadmap 1.9): what debit notes took off it, never more than its quantity."""
    __tablename__ = "supplier_bill_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_supplier_bill_lines_qty"),
                      CheckConstraint("unit_price >= 0", name="ck_supplier_bill_lines_price"),
                      CheckConstraint("debited_qty >= 0 AND debited_qty <= qty", name="ck_supplier_bill_lines_debited"),
                      UniqueConstraint("bill_id", "po_line_id"),
                      tfk("supplier_bill_lines", "bill_id", "supplier_bills"),
                      tfk("supplier_bill_lines", "po_line_id", "po_lines"),
                      tfk("supplier_bill_lines", "item_id", "items"),
                      Index("ix_supplier_bill_lines_po_line", "tenant_id", "po_line_id"), tenant_unique("supplier_bill_lines"),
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
    debited_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")


RETURN_STATUSES = ("posted", "reversed")


class VendorReturn(Base):
    """Goods sent back to the supplier against a PO's goods receipt lines (roadmap 1.9): numbered RV-26-27-000001 per
    company and financial year, dated, from one warehouse of the company (any, a non-sellable quarantine included), at
    that warehouse's moving-average cost (value). The part not yet billed clears GRNI at the receipt price (grni_value)
    by its own entry (VENDOR_RETURN, ref the PO: Dr 2200 / Cr 1200, the difference to 5100; none when every unit was
    billed); the billed part raises its debit note. Reversed whole, once, only without a debit note (status reversed);
    otherwise never changed (a trigger)."""
    __tablename__ = "vendor_returns"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("vendor_returns"),
                      UniqueConstraint("entry_id", name="uq_vendor_returns_entry_id"),
                      one_of("vendor_returns", "status", RETURN_STATUSES),
                      CheckConstraint("value >= 0 AND grni_value >= 0", name="ck_vendor_returns_value"),
                      tfk("vendor_returns", "po_id", "purchase_orders"), tfk("vendor_returns", "vendor_id", "partners"),
                      tfk("vendor_returns", "warehouse_id", "warehouses"), tfk("vendor_returns", "entry_id", "journal_entries"),
                      tfk("vendor_returns", "created_by", "users"),
                      Index("ix_vendor_returns_po", "tenant_id", "po_id"), Index("ix_vendor_returns_date", "tenant_id", "entry_date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    po_id: Mapped[int] = mapped_column(Integer)
    vendor_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)             # its business date
    value: Mapped[Decimal] = mapped_column(Value)              # the stock cost that left
    grni_value: Mapped[Decimal] = mapped_column(Money)         # GRNI cleared by the part not yet billed
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="posted")
    reason: Mapped[str] = mapped_column(String(200))
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["VendorReturnLine"]] = relationship(cascade="all, delete-orphan", order_by="VendorReturnLine.id")


class VendorReturnLine(Base):
    """What a return sent back of one goods receipt line (append-only): never more than the receipt line less its other
    posted returns, of its PO line and item (a database trigger), at the warehouse's average cost (value), and the stock
    movement that took it out. unbilled_qty of it was not billed yet: it cleared grni_value from GRNI, its cost
    unbilled_value; the rest is on the return's debit note."""
    __tablename__ = "vendor_return_lines"
    __table_args__ = (CheckConstraint("qty > 0 AND value >= 0", name="ck_vendor_return_lines_qty"),
                      CheckConstraint("unbilled_qty >= 0 AND unbilled_qty <= qty AND unbilled_value >= 0 AND "
                                      "unbilled_value <= value AND grni_value >= 0", name="ck_vendor_return_lines_unbilled"),
                      UniqueConstraint("return_id", "receipt_line_id"),
                      UniqueConstraint("ledger_id", name="uq_vendor_return_lines_ledger_id"),
                      tfk("vendor_return_lines", "return_id", "vendor_returns"),
                      tfk("vendor_return_lines", "receipt_line_id", "goods_receipt_lines"),
                      tfk("vendor_return_lines", "po_line_id", "po_lines"), tfk("vendor_return_lines", "item_id", "items"),
                      tfk("vendor_return_lines", "ledger_id", "stock_ledger"), tenant_unique("vendor_return_lines"),
                      Index("ix_vendor_return_lines_receipt_line", "tenant_id", "receipt_line_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    return_id: Mapped[int] = mapped_column(Integer)
    receipt_line_id: Mapped[int] = mapped_column(Integer)
    po_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    value: Mapped[Decimal] = mapped_column(Value)
    unbilled_qty: Mapped[Decimal] = mapped_column(Qty)
    unbilled_value: Mapped[Decimal] = mapped_column(Value)
    grni_value: Mapped[Decimal] = mapped_column(Money)
    ledger_id: Mapped[int] = mapped_column(Integer)


class SupplierDebitNote(Base):
    """What a return took off the supplier's bills (roadmap 1.9), raised by the return itself for its billed part (UNIQUE
    return_id): numbered DN-26-27-000001 per company and financial year, dated the return's posting, its lines the bill
    lines' amounts in proportion (the note that completes a bill line takes what is left of it, so its GST split matches
    the bill). Posted by its own entry (DEBIT_NOTE, ref the PO): Dr 2000 ap_amount and, beyond what the PO still owed,
    Dr 1500 advance_amount; Cr 1200 the stock cost; Cr 1401-1403 the input GST reversed; the difference to 5100.
    Append-only: never reversed; only supplier_credit_ref, the supplier's own credit note number, is recorded once later
    (a trigger)."""
    __tablename__ = "supplier_debit_notes"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("supplier_debit_notes"),
                      UniqueConstraint("entry_id", name="uq_supplier_debit_notes_entry_id"),
                      UniqueConstraint("return_id", name="uq_supplier_debit_notes_return_id"),
                      tfk("supplier_debit_notes", "po_id", "purchase_orders"),
                      tfk("supplier_debit_notes", "vendor_id", "partners"),
                      tfk("supplier_debit_notes", "return_id", "vendor_returns"),
                      tfk("supplier_debit_notes", "entry_id", "journal_entries"),
                      tfk("supplier_debit_notes", "created_by", "users"),
                      pg_check("total = net_total + tax_total AND tax_total = cgst_total + sgst_total + igst_total AND "
                               "cgst_total = sgst_total AND total = ap_amount + advance_amount AND net_total >= 0 AND "
                               "cgst_total >= 0 AND igst_total >= 0 AND ap_amount >= 0 AND advance_amount >= 0 AND "
                               "cost >= 0 AND variance = cost - net_total", name="ck_supplier_debit_notes_amounts"),
                      Index("ix_supplier_debit_notes_po", "tenant_id", "po_id"),
                      Index("ix_supplier_debit_notes_date", "tenant_id", "note_date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    po_id: Mapped[int] = mapped_column(Integer)
    vendor_id: Mapped[int] = mapped_column(Integer)
    return_id: Mapped[int] = mapped_column(Integer)
    note_date: Mapped[date] = mapped_column(Date)
    net_total: Mapped[Decimal] = mapped_column(Money)
    cgst_total: Mapped[Decimal] = mapped_column(Money)
    sgst_total: Mapped[Decimal] = mapped_column(Money)
    igst_total: Mapped[Decimal] = mapped_column(Money)
    tax_total: Mapped[Decimal] = mapped_column(Money)
    total: Mapped[Decimal] = mapped_column(Money)               # net + GST reversed: what it takes off the supplier
    cost: Mapped[Decimal] = mapped_column(Value)                # the stock cost of the billed part (Cr 1200)
    variance: Mapped[Decimal] = mapped_column(Money)            # cost - net: Dr 5100 when positive, Cr when negative
    ap_amount: Mapped[Decimal] = mapped_column(Money)           # off what the PO still owed (Dr 2000)
    advance_amount: Mapped[Decimal] = mapped_column(Money)      # beyond it: the supplier owes it back (Dr 1500)
    entry_id: Mapped[int] = mapped_column(Integer)
    supplier_credit_ref: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["SupplierDebitNoteLine"]] = relationship(order_by="SupplierDebitNoteLine.id")


class SupplierDebitNoteLine(Base):
    """What a debit note takes off one bill line for one return line (append-only; a trigger checks the links and that a
    bill line's debit notes never come to more than its quantity): the quantity at the bill's price, its net value, the
    stock cost that left, and the input GST reversed with the bill line's rate and split. gst_reversed is false on a
    value-only line, after 30 November following the bill's financial year (CGST Act section 34(2)): no GST then."""
    __tablename__ = "supplier_debit_note_lines"
    __table_args__ = (UniqueConstraint("return_line_id", "bill_line_id"),
                      tfk("supplier_debit_note_lines", "note_id", "supplier_debit_notes"),
                      tfk("supplier_debit_note_lines", "return_line_id", "vendor_return_lines"),
                      tfk("supplier_debit_note_lines", "bill_id", "supplier_bills"),
                      tfk("supplier_debit_note_lines", "bill_line_id", "supplier_bill_lines"),
                      tfk("supplier_debit_note_lines", "po_line_id", "po_lines"),
                      tfk("supplier_debit_note_lines", "item_id", "items"), tenant_unique("supplier_debit_note_lines"),
                      CheckConstraint("qty > 0 AND value >= 0 AND cost >= 0", name="ck_supplier_debit_note_lines_qty"),
                      CheckConstraint("cgst = sgst AND cgst >= 0 AND igst >= 0 AND (cgst = 0 OR igst = 0) AND "
                                      "(gst_reversed OR (cgst = 0 AND igst = 0))", name="ck_supplier_debit_note_lines_gst"),
                      one_of("supplier_debit_note_lines", "supply", ("intra", "inter")),
                      Index("ix_supplier_debit_note_lines_note", "tenant_id", "note_id"),
                      Index("ix_supplier_debit_note_lines_bill_line", "tenant_id", "bill_line_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    note_id: Mapped[int] = mapped_column(Integer)
    return_line_id: Mapped[int] = mapped_column(Integer)
    bill_id: Mapped[int] = mapped_column(Integer)
    bill_line_id: Mapped[int] = mapped_column(Integer)
    po_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    value: Mapped[Decimal] = mapped_column(Money)
    cost: Mapped[Decimal] = mapped_column(Value)
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    supply: Mapped[str | None] = mapped_column(String(5), nullable=True)
    cgst: Mapped[Decimal] = mapped_column(Money)
    sgst: Mapped[Decimal] = mapped_column(Money)
    igst: Mapped[Decimal] = mapped_column(Money)
    gst_reversed: Mapped[bool] = mapped_column(Boolean)


PAYMENT_METHODS = ("cash", "bank", "upi", "cheque", "card", "other")      # other: payments migrated from before 1.10
PAYMENT_STATUSES = ("posted", "reversed")
# allocation: money applied to a document; unallocation: taken off it again, back to the payment's advance;
# payment_reversal: taken off it when the whole payment is reversed; debit_note: taken off it by a debit note (roadmap
# 1.9) on a bill that was paid, back to the payment's advance. Only an allocation is ever undone, once.
PAYMENT_ALLOCATION_KINDS = ("allocation", "unallocation", "payment_reversal", "debit_note")
BALANCE_KINDS = ("bill", "received_before_bills")


class SupplierPayment(Base):
    """Money paid to a supplier (roadmap 1.10): numbered PV-26-27-000001 per company and financial year, dated, by a
    method (and a reference: UTR, cheque number), applied to the supplier's documents by its allocations; what none
    holds (unallocated) is a supplier advance, an asset (1500 Supplier Advances). Posted by its own journal entry
    (VENDOR_PAYMENT, ref the payment): Dr 2000 what it allocates / Dr 1500 the rest / Cr 1000; a payment from before
    1.10 became a payment pointing at its SUPPLIER_PAYMENT entry (ref the PO). Reversed whole, once (status reversed,
    unallocated 0). Only status and unallocated ever change (a trigger); entry_id is set in the transaction that makes
    it (a deferred trigger refuses a commit without)."""
    __tablename__ = "supplier_payments"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("supplier_payments"),
                      UniqueConstraint("entry_id", name="uq_supplier_payments_entry_id"),
                      one_of("supplier_payments", "method", PAYMENT_METHODS),
                      one_of("supplier_payments", "status", PAYMENT_STATUSES),
                      pg_check("amount > 0 AND unallocated >= 0 AND unallocated <= amount "
                               "AND (status = 'posted' OR unallocated = 0)", name="ck_supplier_payments_amounts"),
                      tfk("supplier_payments", "vendor_id", "partners"),
                      tfk("supplier_payments", "entry_id", "journal_entries"),
                      tfk("supplier_payments", "created_by", "users"),
                      Index("ix_supplier_payments_vendor", "tenant_id", "vendor_id"),
                      Index("ix_supplier_payments_date", "tenant_id", "payment_date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    vendor_id: Mapped[int] = mapped_column(Integer)
    payment_date: Mapped[date] = mapped_column(Date)              # its business date (its entry's)
    amount: Mapped[Decimal] = mapped_column(Money)
    unallocated: Mapped[Decimal] = mapped_column(Money)           # the advance: on no document
    method: Mapped[str] = mapped_column(String(10))
    reference: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="posted")
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)   # NULL: a payment posted before 0.2.6
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    allocations: Mapped[list["SupplierPaymentAllocation"]] = relationship(order_by="SupplierPaymentAllocation.id")


class BillBalance(Base):
    """What is paid and debited on one payable document (roadmap 1.10; bills themselves never change): a posted bill
    (kind bill), or what a PO's receipts from before bills (0.2.7) left payable (kind received_before_bills, one per
    PO). Its total (a trigger keeps a bill's equal to the bill's value), the sum of its allocations and of its debit
    notes; together never more than the total (CHECK): open = total - allocated - debited. doc_date: the bill's posting
    date (or the PO's first receipt's), the earliest a payment may pay it; due_date as the payables list shows it.
    Locked FOR UPDATE by whatever allocates to it or debits it."""
    __tablename__ = "bill_balances"
    __table_args__ = (tenant_unique("bill_balances"),
                      UniqueConstraint("tenant_id", "bill_id", name="uq_bill_balances_bill"),
                      Index("ux_bill_balances_before_bills", "tenant_id", "po_id", unique=True,
                            postgresql_where=text("kind = 'received_before_bills'"),
                            sqlite_where=text("kind = 'received_before_bills'")),
                      one_of("bill_balances", "kind", BALANCE_KINDS),
                      CheckConstraint("(kind = 'bill') = (bill_id IS NOT NULL)", name="ck_bill_balances_bill"),
                      tfk("bill_balances", "bill_id", "supplier_bills"),
                      tfk("bill_balances", "po_id", "purchase_orders"),
                      tfk("bill_balances", "vendor_id", "partners"),
                      pg_check("allocated >= 0 AND debited >= 0 AND allocated + debited <= total",
                               name="ck_bill_balances_allocated"),
                      Index("ix_bill_balances_vendor", "tenant_id", "vendor_id"),
                      Index("ix_bill_balances_po", "tenant_id", "po_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(24))
    bill_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    po_id: Mapped[int] = mapped_column(Integer)
    vendor_id: Mapped[int] = mapped_column(Integer)
    doc_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    total: Mapped[Decimal] = mapped_column(Money)
    allocated: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
    debited: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")


class SupplierPaymentAllocation(Base):
    """What a supplier payment applies to one document (roadmap 1.10), append-only: an allocation (amount > 0), or the
    undoing of one (amount < 0, reverses_id: once, the exact opposite, of the same payment and document: a database
    trigger checks it, and that the document is the payment's supplier's and dated on or before it). entry_id: the
    entry that moved it between 1500 and 2000 (a later allocation, an unallocation, a debit note's); NULL when the
    payment's own entry or its reversal holds it."""
    __tablename__ = "supplier_payment_allocations"
    __table_args__ = (tenant_unique("supplier_payment_allocations"),
                      one_of("supplier_payment_allocations", "kind", PAYMENT_ALLOCATION_KINDS),
                      UniqueConstraint("reverses_id", name="uq_supplier_payment_allocations_reverses_id"),
                      CheckConstraint("amount <> 0 AND (kind = 'allocation') = (amount > 0) AND "
                                      "(kind = 'allocation') = (reverses_id IS NULL)",
                                      name="ck_supplier_payment_allocations_amount"),
                      tfk("supplier_payment_allocations", "payment_id", "supplier_payments"),
                      tfk("supplier_payment_allocations", "balance_id", "bill_balances"),
                      tfk("supplier_payment_allocations", "reverses_id", "supplier_payment_allocations"),
                      tfk("supplier_payment_allocations", "entry_id", "journal_entries"),
                      tfk("supplier_payment_allocations", "created_by", "users"),
                      Index("ix_supplier_payment_allocations_payment", "tenant_id", "payment_id"),
                      Index("ix_supplier_payment_allocations_balance", "tenant_id", "balance_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    payment_id: Mapped[int] = mapped_column(Integer)
    balance_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(Money)
    allocation_date: Mapped[date] = mapped_column(Date)
    reverses_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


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
                              POLine.received_qty - POLine.returned_qty > POLine.billed_qty - POLine.debited_qty - held)
    posted = exists().where(SupplierBill.tenant_id == PurchaseOrder.tenant_id, SupplierBill.po_id == PurchaseOrder.id,
                            SupplierBill.status == "posted")
    billed_any, received = or_(PurchaseOrder.billed > 0, posted), PurchaseOrder.status == "received"
    billed_all = and_(received, billed_any, ~unbilled)
    return case(
        (PurchaseOrder.status == "draft", "ordered"),
        (PurchaseOrder.status.in_(("approved", "rejected", "cancelled")), PurchaseOrder.status),
        (and_(billed_all, PurchaseOrder.paid + PurchaseOrder.debited == PurchaseOrder.billed), "paid"),
        (PurchaseOrder.paid > 0, "partly_paid"),
        (billed_all, "billed"),
        (billed_any, "partly_billed"),
        (received, "received"),
        else_="partly_received")


PO_CYCLE = _cycle_expression()
