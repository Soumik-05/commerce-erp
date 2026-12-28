from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, Numeric, String,
                        UniqueConstraint)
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
                      CheckConstraint("paid >= 0 AND credited >= 0 AND paid + credited <= invoiced",
                                      name="ck_sales_orders_paid"),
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
    # the sum of the order's invoices (roadmap 1.5): payments go up to it (CHECK paid <= invoiced)
    invoiced: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
    # the sum of the order's credit notes (roadmap 1.7): payments go up to invoiced - credited
    credited: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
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
    """shipped_qty: what the order's posted shipments of this line hold (roadmap 1.3); cancelled_qty: its unshipped rest
    cancelled (1.5), so it ships and bills qty - cancelled_qty in the end; invoiced_qty: what its invoices bill, never
    more than shipped (an invoiced shipment is not reversed); returned_qty: what its posted returns brought back (1.7),
    never more than invoiced (only invoiced shipments are returned). Returned goods are not shipped again on the order."""
    __tablename__ = "so_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_so_qty"), tfk("so_lines", "so_id", "sales_orders"),
                      CheckConstraint("shipped_qty >= 0 AND cancelled_qty >= 0 AND shipped_qty + cancelled_qty <= qty AND "
                                      "invoiced_qty >= 0 AND invoiced_qty <= shipped_qty", name="ck_so_lines_shipped"),
                      tfk("so_lines", "item_id", "items"), Index("ix_so_lines_so", "so_id"), tenant_unique("so_lines"),
                      CheckConstraint("(gst_rate IS NULL) = (taxable_value IS NULL) AND (gst_rate IS NULL) = (cgst IS NULL) "
                                      "AND (gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL)",
                                      name="ck_so_lines_gst"),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_so_lines_gst_rate"),
                      CheckConstraint("cgst = sgst AND (cgst = 0 OR igst = 0) AND cgst >= 0 AND igst >= 0",
                                      name="ck_so_lines_gst_split"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_so_lines_hsn_code"),
                      CheckConstraint("returned_qty >= 0 AND returned_qty <= invoiced_qty", name="ck_so_lines_returned"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    so_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    shipped_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
    cancelled_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
    invoiced_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
    returned_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"), server_default="0")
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
                      UniqueConstraint("tenant_id", "so_id", "id", name="uq_shipments_so_id"),  # returns' key (1.7)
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
                      Index("ix_shipment_lines_so_line", "tenant_id", "so_line_id"),
                      tenant_unique("shipment_lines"))       # the target of invoice lines' composite key (1.5)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    shipment_id: Mapped[int] = mapped_column(Integer)
    so_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    value: Mapped[Decimal] = mapped_column(Value)
    ledger_id: Mapped[int] = mapped_column(Integer)


INVOICE_MODES = ("flat", "line")


class Invoice(Base):
    """A tax invoice (roadmap 1.5): numbered INV-26-27-000001 per company and financial year (16 characters, rule 46),
    dated its posting, due its date plus the customer's payment terms then, its amounts the sums of its lines, posted by
    its own journal entry (INVOICE, ref the order) and append-only: never changed once made (a credit note corrects
    it, 1.7). The seller and the buyer as they were when it was made (name, address, GSTIN, state). One per shipment
    through the API; those from before 1.5 may cover every shipment of their order."""
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("invoices"), UniqueConstraint("entry_id", name="uq_invoices_entry_id"),
                      tfk("invoices", "so_id", "sales_orders"), tfk("invoices", "customer_id", "partners"),
                      tfk("invoices", "entry_id", "journal_entries"), tfk("invoices", "created_by", "users"),
                      one_of("invoices", "tax_mode", INVOICE_MODES), one_of("invoices", "supply", SUPPLIES),
                      gst_state_check("invoices", "place_of_supply"),
                      CheckConstraint("due_date >= invoice_date", name="ck_invoices_due_date"),
                      CheckConstraint("total = net_total + tax_total AND cgst_total = sgst_total AND net_total >= 0 AND "
                                      "tax_total >= 0 AND cgst_total >= 0 AND igst_total >= 0 AND ("
                                      "(tax_mode = 'line' AND tax_total = cgst_total + sgst_total + igst_total) OR "
                                      "(tax_mode = 'flat' AND cgst_total = 0 AND igst_total = 0))", name="ck_invoices_amounts"),
                      CheckConstraint("(tax_mode = 'flat') = (place_of_supply IS NULL) AND "
                                      "(place_of_supply IS NULL) = (supply IS NULL)", name="ck_invoices_gst"),
                      Index("ix_invoices_so", "tenant_id", "so_id"), Index("ix_invoices_date", "tenant_id", "invoice_date"),
                      Index("ix_invoices_customer", "tenant_id", "customer_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    so_id: Mapped[int] = mapped_column(Integer)
    customer_id: Mapped[int] = mapped_column(Integer)
    invoice_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    tax_mode: Mapped[str] = mapped_column(String(4))
    place_of_supply: Mapped[str | None] = mapped_column(String(2), nullable=True)
    supply: Mapped[str | None] = mapped_column(String(5), nullable=True)
    net_total: Mapped[Decimal] = mapped_column(Money)
    cgst_total: Mapped[Decimal] = mapped_column(Money)
    sgst_total: Mapped[Decimal] = mapped_column(Money)
    igst_total: Mapped[Decimal] = mapped_column(Money)
    tax_total: Mapped[Decimal] = mapped_column(Money)
    total: Mapped[Decimal] = mapped_column(Money)
    entry_id: Mapped[int] = mapped_column(Integer)
    seller_name: Mapped[str] = mapped_column(String(200))
    seller_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    seller_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)   # NULL only on flat invoices from before 1.4
    seller_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    buyer_name: Mapped[str] = mapped_column(String(200))
    buyer_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    buyer_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)    # NULL: a consumer (B2C)
    buyer_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)        # NULL: an invoice entry before 0.2.6
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["InvoiceLine"]] = relationship(order_by="InvoiceLine.id")


class InvoiceLine(Base):
    """What an invoice bills of one shipment line: exactly its quantity (a database trigger checks it against the posted
    shipment line; UNIQUE shipment_line_id: once), at the order line's price, with the order line's frozen HSN and rate
    and its tax (roadmap 1.5: line_tax on this quantity; the invoice that completes the order line takes the
    remainder). description and uom: the item's then. NULL rate and split on flat invoices (before 1.4)."""
    __tablename__ = "invoice_lines"
    __table_args__ = (UniqueConstraint("shipment_line_id", name="uq_invoice_lines_shipment_line_id"), tfk("invoice_lines", "invoice_id", "invoices"),
                      tfk("invoice_lines", "so_line_id", "so_lines"), tfk("invoice_lines", "shipment_line_id", "shipment_lines"),
                      tfk("invoice_lines", "item_id", "items"),
                      CheckConstraint("qty > 0", name="ck_invoice_lines_qty"),
                      CheckConstraint("taxable_value >= 0 AND tax >= 0", name="ck_invoice_lines_amounts"),
                      CheckConstraint("(gst_rate IS NULL) = (cgst IS NULL) AND (gst_rate IS NULL) = (sgst IS NULL) AND "
                                      "(gst_rate IS NULL) = (igst IS NULL) AND (gst_rate IS NULL OR "
                                      "(tax = cgst + sgst + igst AND cgst = sgst AND (cgst = 0 OR igst = 0)))",
                                      name="ck_invoice_lines_gst"),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_invoice_lines_gst_rate"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_invoice_lines_hsn_code"),
                      Index("ix_invoice_lines_invoice", "tenant_id", "invoice_id"),
                      Index("ix_invoice_lines_so_line", "tenant_id", "so_line_id"),
                      tenant_unique("invoice_lines"))       # the target of credit note lines' composite key (1.7)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    invoice_id: Mapped[int] = mapped_column(Integer)
    so_line_id: Mapped[int] = mapped_column(Integer)
    shipment_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(200))
    uom: Mapped[str] = mapped_column(String(10))
    hsn_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    taxable_value: Mapped[Decimal] = mapped_column(Money)
    cgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    sgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    igst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    tax: Mapped[Decimal] = mapped_column(Money)


RECEIPT_METHODS = ("cash", "bank", "upi", "cheque", "card", "other")      # other: payments migrated from before 1.6
RECEIPT_STATUSES = ("posted", "reversed")
# allocation: money applied to an invoice; unallocation: taken off it again, back to the receipt's advance; receipt_reversal:
# taken off it when the whole receipt is reversed (a bounced cheque). Only an allocation is ever undone, once.
# credit_note (roadmap 1.7): taken off it by a credit note, back to the receipt's advance (the money of a paid invoice
# whose goods came back).
ALLOCATION_KINDS = ("allocation", "unallocation", "receipt_reversal", "credit_note")


class CustomerReceipt(Base):
    """Money received from a customer (roadmap 1.6): numbered RC-26-27-000001 per company and financial year, dated, by
    a method (and a reference: UTR, cheque number), applied to the customer's invoices by its allocations; what no
    invoice holds (unallocated) is the customer's advance, a liability (2300 Customer Advances). Posted by its own
    journal entry (RECEIPT, ref the receipt): Dr 1000 / Cr 1100 what it allocates / Cr 2300 the rest; a payment from
    before 1.6 became a receipt pointing at its PAYMENT entry (ref the order). Reversed whole, once (status reversed,
    unallocated 0), never once part of it is refunded. refunded (roadmap 1.7): what of its advance went back to the
    customer (its refunds), so amount = what its allocations apply + unallocated + refunded. entry_id is set in the
    transaction that makes it (a deferred trigger refuses a commit without)."""
    __tablename__ = "customer_receipts"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("customer_receipts"),
                      UniqueConstraint("entry_id", name="uq_customer_receipts_entry_id"),
                      one_of("customer_receipts", "method", RECEIPT_METHODS),
                      one_of("customer_receipts", "status", RECEIPT_STATUSES),
                      CheckConstraint("amount > 0 AND unallocated >= 0 AND refunded >= 0 AND unallocated + refunded <= amount "
                                      "AND (status = 'posted' OR (unallocated = 0 AND refunded = 0))",
                                      name="ck_customer_receipts_amounts"),
                      tfk("customer_receipts", "customer_id", "partners"),
                      tfk("customer_receipts", "entry_id", "journal_entries"),
                      tfk("customer_receipts", "created_by", "users"),
                      Index("ix_customer_receipts_customer", "tenant_id", "customer_id"),
                      Index("ix_customer_receipts_date", "tenant_id", "receipt_date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    customer_id: Mapped[int] = mapped_column(Integer)
    receipt_date: Mapped[date] = mapped_column(Date)              # its business date (its entry's)
    amount: Mapped[Decimal] = mapped_column(Money)
    unallocated: Mapped[Decimal] = mapped_column(Money)           # the advance: on no invoice
    refunded: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")   # given back (1.7)
    method: Mapped[str] = mapped_column(String(10))
    reference: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="posted")
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)   # NULL: a payment posted before 0.2.6
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    allocations: Mapped[list["ReceiptAllocation"]] = relationship(order_by="ReceiptAllocation.id")
    refunds: Mapped[list["CustomerRefund"]] = relationship(order_by="CustomerRefund.id")


class ReceiptAllocation(Base):
    """What a receipt applies to one invoice (roadmap 1.6), append-only: an allocation (amount > 0), or the undoing of
    one (amount < 0, reverses_id: once, the exact opposite, of the same receipt and invoice: a database trigger checks
    it, and that the invoice is the receipt's customer's and dated on or before it). entry_id: the entry that moved it
    between 2300 and 1100; NULL when the receipt's own entry or its reversal holds it."""
    __tablename__ = "receipt_allocations"
    __table_args__ = (tenant_unique("receipt_allocations"), one_of("receipt_allocations", "kind", ALLOCATION_KINDS),
                      UniqueConstraint("reverses_id", name="uq_receipt_allocations_reverses_id"),
                      CheckConstraint("amount <> 0 AND (kind = 'allocation') = (amount > 0) AND "
                                      "(kind = 'allocation') = (reverses_id IS NULL)", name="ck_receipt_allocations_amount"),
                      tfk("receipt_allocations", "receipt_id", "customer_receipts"),
                      tfk("receipt_allocations", "invoice_id", "invoices"),
                      tfk("receipt_allocations", "reverses_id", "receipt_allocations"),
                      tfk("receipt_allocations", "entry_id", "journal_entries"),
                      tfk("receipt_allocations", "created_by", "users"),
                      Index("ix_receipt_allocations_receipt", "tenant_id", "receipt_id"),
                      Index("ix_receipt_allocations_invoice", "tenant_id", "invoice_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    receipt_id: Mapped[int] = mapped_column(Integer)
    invoice_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(Money)
    allocation_date: Mapped[date] = mapped_column(Date)
    reverses_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InvoiceBalance(Base):
    """What has been paid on one invoice (roadmap 1.6; invoices themselves never change): its total (a trigger keeps it
    the invoice's), the sum of its allocations and that of its credit notes (credited, 1.7); together never more than
    the total (CHECK): open = total - allocated - credited. Locked FOR UPDATE by whatever allocates to it or credits
    it."""
    __tablename__ = "invoice_balances"
    __table_args__ = (UniqueConstraint("tenant_id", "invoice_id", name="uq_invoice_balances_invoice"),
                      tfk("invoice_balances", "invoice_id", "invoices"),
                      CheckConstraint("allocated >= 0 AND credited >= 0 AND allocated + credited <= total",
                                      name="ck_invoice_balances_allocated"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    invoice_id: Mapped[int] = mapped_column(Integer)
    total: Mapped[Decimal] = mapped_column(Money)
    allocated: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")
    credited: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), server_default="0")


RETURN_STATUSES = ("posted", "reversed")


class SalesReturn(Base):
    """Goods a customer sent back from one invoiced shipment of their order (roadmap 1.7): numbered SR-26-27-000001 per
    company and financial year, dated, into a warehouse of the company (the shipment's by default; a non-sellable one,
    a returns quarantine, keeps them out of sale), at the cost they left with (value), posted by its own entry
    (SO_RETURN of the order, as shipments: Dr 1200 / Cr 5000) and one stock movement per line, with a reason. Its credit
    note reduces what the customer owes. Reversed whole, once, only before its credit note (status reversed); otherwise
    never changed (a trigger)."""
    __tablename__ = "sales_returns"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("sales_returns"),
                      UniqueConstraint("entry_id", name="uq_sales_returns_entry_id"),
                      one_of("sales_returns", "status", RETURN_STATUSES),
                      CheckConstraint("value >= 0", name="ck_sales_returns_value"),
                      tfk("sales_returns", "so_id", "sales_orders"),
                      ForeignKeyConstraint(["tenant_id", "so_id", "shipment_id"],
                                           ["shipments.tenant_id", "shipments.so_id", "shipments.id"],
                                           name="fk_sales_returns_shipment_id"),
                      tfk("sales_returns", "warehouse_id", "warehouses"), tfk("sales_returns", "entry_id", "journal_entries"),
                      tfk("sales_returns", "created_by", "users"),
                      Index("ix_sales_returns_so", "tenant_id", "so_id"), Index("ix_sales_returns_date", "tenant_id", "entry_date"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    so_id: Mapped[int] = mapped_column(Integer)
    shipment_id: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date)             # its business date
    value: Mapped[Decimal] = mapped_column(Value)              # the cost the goods came back at
    entry_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="posted")
    reason: Mapped[str] = mapped_column(String(200))
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["SalesReturnLine"]] = relationship(cascade="all, delete-orphan", order_by="SalesReturnLine.id")


class SalesReturnLine(Base):
    """What a return brought back of one shipment line (append-only): never more than the shipment line less its other
    posted returns, of its own order line and item (a database trigger), at the cost it left with in proportion (the
    return that completes the shipment line takes what is left of its value), and the stock movement that received it."""
    __tablename__ = "sales_return_lines"
    __table_args__ = (CheckConstraint("qty > 0", name="ck_sales_return_lines_qty"),
                      CheckConstraint("value >= 0", name="ck_sales_return_lines_value"),
                      UniqueConstraint("return_id", "shipment_line_id"),
                      UniqueConstraint("ledger_id", name="uq_sales_return_lines_ledger_id"),
                      tfk("sales_return_lines", "return_id", "sales_returns"),
                      tfk("sales_return_lines", "shipment_line_id", "shipment_lines"),
                      tfk("sales_return_lines", "so_line_id", "so_lines"), tfk("sales_return_lines", "item_id", "items"),
                      tfk("sales_return_lines", "ledger_id", "stock_ledger"), tenant_unique("sales_return_lines"),
                      Index("ix_sales_return_lines_shipment_line", "tenant_id", "shipment_line_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    return_id: Mapped[int] = mapped_column(Integer)
    shipment_line_id: Mapped[int] = mapped_column(Integer)
    so_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    qty: Mapped[Decimal] = mapped_column(Qty)
    value: Mapped[Decimal] = mapped_column(Value)
    ledger_id: Mapped[int] = mapped_column(Integer)


class CreditNote(Base):
    """A credit note (roadmap 1.7): the tax document that gives back what one return brought back (UNIQUE return_id),
    naming the original invoice (rule 53), numbered CN-26-27-000001 per company and financial year, dated its posting,
    its lines the invoice lines' amounts in proportion to what came back (the credit note that completes an invoice line
    takes what is left of it, so its GST split matches the invoice), the seller and buyer as on the invoice, posted by
    its own entry (CREDIT_NOTE, ref the order) and append-only: never changed or reversed."""
    __tablename__ = "credit_notes"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("credit_notes"),
                      UniqueConstraint("entry_id", name="uq_credit_notes_entry_id"),
                      UniqueConstraint("return_id", name="uq_credit_notes_return_id"),
                      tfk("credit_notes", "so_id", "sales_orders"), tfk("credit_notes", "invoice_id", "invoices"),
                      tfk("credit_notes", "return_id", "sales_returns"), tfk("credit_notes", "customer_id", "partners"),
                      tfk("credit_notes", "entry_id", "journal_entries"), tfk("credit_notes", "created_by", "users"),
                      one_of("credit_notes", "tax_mode", INVOICE_MODES), one_of("credit_notes", "supply", SUPPLIES),
                      gst_state_check("credit_notes", "place_of_supply"),
                      CheckConstraint("total = net_total + tax_total AND cgst_total = sgst_total AND net_total >= 0 AND "
                                      "tax_total >= 0 AND cgst_total >= 0 AND igst_total >= 0 AND ("
                                      "(tax_mode = 'line' AND tax_total = cgst_total + sgst_total + igst_total) OR "
                                      "(tax_mode = 'flat' AND cgst_total = 0 AND igst_total = 0))",
                                      name="ck_credit_notes_amounts"),
                      CheckConstraint("(tax_mode = 'flat') = (place_of_supply IS NULL) AND "
                                      "(place_of_supply IS NULL) = (supply IS NULL)", name="ck_credit_notes_gst"),
                      Index("ix_credit_notes_so", "tenant_id", "so_id"), Index("ix_credit_notes_invoice", "tenant_id", "invoice_id"),
                      Index("ix_credit_notes_date", "tenant_id", "note_date"),
                      Index("ix_credit_notes_customer", "tenant_id", "customer_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    so_id: Mapped[int] = mapped_column(Integer)
    invoice_id: Mapped[int] = mapped_column(Integer)
    return_id: Mapped[int] = mapped_column(Integer)
    customer_id: Mapped[int] = mapped_column(Integer)
    note_date: Mapped[date] = mapped_column(Date)
    tax_mode: Mapped[str] = mapped_column(String(4))
    place_of_supply: Mapped[str | None] = mapped_column(String(2), nullable=True)
    supply: Mapped[str | None] = mapped_column(String(5), nullable=True)
    net_total: Mapped[Decimal] = mapped_column(Money)
    cgst_total: Mapped[Decimal] = mapped_column(Money)
    sgst_total: Mapped[Decimal] = mapped_column(Money)
    igst_total: Mapped[Decimal] = mapped_column(Money)
    tax_total: Mapped[Decimal] = mapped_column(Money)
    total: Mapped[Decimal] = mapped_column(Money)
    reason: Mapped[str] = mapped_column(String(200))
    entry_id: Mapped[int] = mapped_column(Integer)
    seller_name: Mapped[str] = mapped_column(String(200))
    seller_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    seller_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    seller_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    buyer_name: Mapped[str] = mapped_column(String(200))
    buyer_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    buyer_gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    buyer_state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["CreditNoteLine"]] = relationship(order_by="CreditNoteLine.id")


class CreditNoteLine(Base):
    """What a credit note gives back of one invoice line, for one return line of the same shipment line (UNIQUE
    return_line_id): its quantity, at the invoice line's price, HSN and rate, its taxable value and tax in proportion
    (a database trigger checks the links and that an invoice line's credit notes never come to more than it)."""
    __tablename__ = "credit_note_lines"
    __table_args__ = (UniqueConstraint("return_line_id", name="uq_credit_note_lines_return_line_id"),
                      tfk("credit_note_lines", "credit_note_id", "credit_notes"),
                      tfk("credit_note_lines", "invoice_line_id", "invoice_lines"),
                      tfk("credit_note_lines", "return_line_id", "sales_return_lines"),
                      tfk("credit_note_lines", "item_id", "items"),
                      CheckConstraint("qty > 0", name="ck_credit_note_lines_qty"),
                      CheckConstraint("taxable_value >= 0 AND tax >= 0", name="ck_credit_note_lines_amounts"),
                      CheckConstraint("(gst_rate IS NULL) = (cgst IS NULL) AND (gst_rate IS NULL) = (sgst IS NULL) AND "
                                      "(gst_rate IS NULL) = (igst IS NULL) AND (gst_rate IS NULL OR "
                                      "(tax = cgst + sgst + igst AND cgst = sgst AND (cgst = 0 OR igst = 0)))",
                                      name="ck_credit_note_lines_gst"),
                      CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="ck_credit_note_lines_gst_rate"),
                      pg_check(f"hsn_code ~ '{HSN_PATTERN}'", "ck_credit_note_lines_hsn_code"),
                      Index("ix_credit_note_lines_note", "tenant_id", "credit_note_id"),
                      Index("ix_credit_note_lines_invoice_line", "tenant_id", "invoice_line_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    credit_note_id: Mapped[int] = mapped_column(Integer)
    invoice_line_id: Mapped[int] = mapped_column(Integer)
    return_line_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(200))
    uom: Mapped[str] = mapped_column(String(10))
    hsn_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gst_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    qty: Mapped[Decimal] = mapped_column(Qty)
    unit_price: Mapped[Decimal] = mapped_column(Money)
    taxable_value: Mapped[Decimal] = mapped_column(Money)
    cgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    sgst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    igst: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    tax: Mapped[Decimal] = mapped_column(Money)


class CustomerRefund(Base):
    """Money given back to a customer out of a receipt's advance (roadmap 1.7, part of R28), append-only: numbered
    RF-26-27-000001 per company and financial year, dated, by a method and reference, with a reason, posted by its own
    entry (REFUND, ref the receipt: Dr 2300 Customer Advances / Cr 1000 Cash). Never reversed."""
    __tablename__ = "customer_refunds"
    __table_args__ = (UniqueConstraint("tenant_id", "number"), tenant_unique("customer_refunds"),
                      UniqueConstraint("entry_id", name="uq_customer_refunds_entry_id"),
                      one_of("customer_refunds", "method", RECEIPT_METHODS),
                      CheckConstraint("amount > 0", name="ck_customer_refunds_amount"),
                      tfk("customer_refunds", "receipt_id", "customer_receipts"),
                      tfk("customer_refunds", "customer_id", "partners"),
                      tfk("customer_refunds", "entry_id", "journal_entries"), tfk("customer_refunds", "created_by", "users"),
                      Index("ix_customer_refunds_receipt", "tenant_id", "receipt_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(16))
    receipt_id: Mapped[int] = mapped_column(Integer)
    customer_id: Mapped[int] = mapped_column(Integer)
    refund_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Money)
    method: Mapped[str] = mapped_column(String(10))
    reference: Mapped[str | None] = mapped_column(String(50), nullable=True)
    reason: Mapped[str] = mapped_column(String(200))
    entry_id: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
