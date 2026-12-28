from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.schemas import Line
from app.core.types import Amount, Qty, StateCode

from .receipts import payment_status
from .service import takes_payment


class SOIn(BaseModel):
    customer_id: int
    warehouse_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)
    place_of_supply: StateCode | None = None    # the ship-to GST state (roadmap 1.4); default the customer's


class SOCancelIn(BaseModel):
    """Why the order is cancelled (kept in the audit log)."""
    reason: str = Field(min_length=3, max_length=500)


class ShipmentLineIn(BaseModel):
    line_id: int        # the order line's id (in the order's lines)
    qty: Qty


class ShipmentIn(BaseModel):
    """A shipment of some of the order's lines (roadmap 1.3); warehouse default the order's."""
    warehouse_id: int | None = None
    lines: list[ShipmentLineIn] = Field(min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None   # business date; default the company's today, never later


class ReturnLineIn(BaseModel):
    line_id: int        # the shipment line's id (in the shipment's lines)
    qty: Qty


class ReturnIn(BaseModel):
    """Goods back from one invoiced shipment (roadmap 1.7): which of its lines and how many, why, into which warehouse
    (default the shipment's; any of the company's, a non-sellable one too), and its business date."""
    lines: list[ReturnLineIn] = Field(min_length=1, max_length=settings.max_lines)
    reason: str = Field(min_length=3, max_length=200)
    warehouse_id: int | None = None
    posting_date: date | None = None


class AllocationIn(BaseModel):
    invoice_id: int
    amount: Amount


class AllocateIn(BaseModel):
    """What to apply of a receipt's advance (roadmap 1.6): to the invoices listed, or left out, to the customer's open
    invoices oldest first; posting_date: its business date."""
    allocations: list[AllocationIn] | None = Field(default=None, min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None


class ReceiptIn(BaseModel):
    """Money received from a customer (roadmap 1.6). allocations: what it pays of which of their invoices; left out, it
    pays their open invoices oldest first; [] keeps it all as an advance. receipt_date: its business date, default the
    company's today, never later."""
    customer_id: int
    amount: Amount
    method: Literal["cash", "bank", "upi", "cheque", "card", "other"]
    reference: str | None = Field(default=None, min_length=1, max_length=50)    # UTR, cheque number
    receipt_date: date | None = None
    allocations: list[AllocationIn] | None = Field(default=None, max_length=settings.max_lines)


CENT, Q4 = Decimal("0.01"), Decimal("0.0001")


def so_dict(so):
    """ordered_total: net plus GST (for the final quantities once a rest is cancelled, roadmap 1.5); invoiced_total: the
    sum of its invoices; total: what is invoiced once it has invoices, the ordered total before; due: total less what
    has been paid (a payment is taken once the order has invoices, up to due). Money to the cent. Each line gives its
    id, what posted shipments hold (shipped_qty), its cancelled rest (cancelled_qty), what its invoices bill
    (invoiced_qty) and what is left to ship (to_ship), roadmaps 1.3 and 1.5. payable: what a payment can take now (what
    its invoices leave due; 0 before any invoice and once paid)."""
    ordered, paid = (so.net_total + so.tax_total).quantize(CENT), (so.paid or Decimal("0")).quantize(CENT)
    invoiced = (so.invoiced or Decimal("0")).quantize(CENT)    # a new order's defaults are 0 until it is read back
    total = invoiced if any(l.invoiced_qty for l in so.lines) else ordered
    per_line = so.tax_mode != "flat"
    split = {f"{k}_total": sum((getattr(l, k) for l in so.lines), Decimal("0")).quantize(CENT) if per_line else None
             for k in ("cgst", "sgst", "igst")}
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "warehouse_id": so.warehouse_id,
            "status": so.status, "net_total": so.net_total.quantize(CENT), "tax_total": so.tax_total.quantize(CENT),
            "total": total, "paid": paid, "due": total - paid, "ordered_total": ordered, "invoiced_total": invoiced,
            "payable": invoiced - paid if takes_payment(so) else Decimal("0.00"),
            "place_of_supply": so.place_of_supply, "supply": so.supply, "tax_mode": so.tax_mode,
            "customer_gstin": so.customer_gstin, "b2b": None if not per_line else so.customer_gstin is not None,
            "price_basis": so.price_basis, **split,
            "lines": [_line(l) for l in so.lines]}


def _line(l) -> dict:
    zero = Decimal("0")                                        # a new line's are the default 0 until it is read back
    shipped, cancelled = (l.shipped_qty or zero).quantize(Q4), (l.cancelled_qty or zero).quantize(Q4)
    money = lambda v: None if v is None else v.quantize(CENT)
    return {"id": l.id, "item_id": l.item_id, "qty": l.qty.quantize(Q4), "unit_price": l.unit_price.quantize(CENT),
            "shipped_qty": shipped, "cancelled_qty": cancelled, "invoiced_qty": (l.invoiced_qty or zero).quantize(Q4),
            "returned_qty": (l.returned_qty or zero).quantize(Q4),        # what its posted returns brought back (1.7)
            "to_ship": (l.qty - cancelled - shipped).quantize(Q4),
            # GST frozen on the line (roadmap 1.4); null on a flat order's lines
            "hsn_code": l.hsn_code, "gst_rate": money(l.gst_rate), "taxable_value": money(l.taxable_value),
            "cgst": money(l.cgst), "sgst": money(l.sgst), "igst": money(l.igst),
            "line_total": None if l.taxable_value is None else (l.taxable_value + l.cgst + l.sgst + l.igst).quantize(CENT)}


def shipment_dict(s, invoice: tuple[int, str] | None = None, returned: dict | None = None):
    """A shipment: number, warehouse, posting date, cost of goods sold (value), status (posted or reversed), who posted
    it, its invoice (invoice_id and invoice_number, null while not invoiced: roadmap 1.5) and its lines (the order line
    each ships, qty and the cost it left stock with, and what its posted returns brought back: returned_qty, 1.7)."""
    back = returned or {}
    return {"id": s.id, "number": s.number, "so_id": s.so_id, "warehouse_id": s.warehouse_id,
            "posting_date": s.entry_date, "value": s.value.quantize(CENT), "status": s.status,
            "created_by": s.created_by, "invoice_id": invoice[0] if invoice else None,
            "invoice_number": invoice[1] if invoice else None,
            "lines": [{"id": l.id, "so_line_id": l.so_line_id, "item_id": l.item_id, "qty": l.qty.quantize(Q4),
                       "value": l.value.quantize(CENT),
                       "returned_qty": back.get(l.id, (Decimal("0"),))[0].quantize(Q4)}
                      for l in s.lines]}   # as read back, also on the POST's answer


def invoice_dict(i, so_number: str | None = None, balance=None) -> dict:
    """A tax invoice (roadmap 1.5): number, dates, the order, seller and buyer as frozen, place of supply, the amounts
    and its lines (description, HSN, rate, qty, unit, price, taxable value, CGST, SGST, IGST, tax); paid (what receipts
    have applied to it), balance (what it leaves open) and payment_status (unpaid, partly_paid, paid: roadmap 1.6)."""
    money = lambda v: None if v is None else v.quantize(CENT)
    paid = balance.allocated if balance is not None else Decimal("0")
    return {"id": i.id, "number": i.number, "so_id": i.so_id, "so_number": so_number, "customer_id": i.customer_id,
            "invoice_date": i.invoice_date, "due_date": i.due_date, "tax_mode": i.tax_mode,
            "place_of_supply": i.place_of_supply, "supply": i.supply, "b2b": i.buyer_gstin is not None,
            "net_total": money(i.net_total), "cgst_total": money(i.cgst_total), "sgst_total": money(i.sgst_total),
            "igst_total": money(i.igst_total), "tax_total": money(i.tax_total), "total": money(i.total),
            "seller": {"name": i.seller_name, "address": i.seller_address, "gstin": i.seller_gstin, "state": i.seller_state},
            "buyer": {"name": i.buyer_name, "address": i.buyer_address, "gstin": i.buyer_gstin, "state": i.buyer_state},
            "created_by": i.created_by, "paid": money(paid), "balance": money(i.total - paid),
            "payment_status": payment_status(i.total, paid),
            "lines": [{"id": l.id, "so_line_id": l.so_line_id, "shipment_line_id": l.shipment_line_id, "item_id": l.item_id,
                       "description": l.description, "uom": l.uom, "hsn_code": l.hsn_code, "gst_rate": money(l.gst_rate),
                       "qty": l.qty.quantize(Q4), "unit_price": money(l.unit_price), "taxable_value": money(l.taxable_value),
                       "cgst": money(l.cgst), "sgst": money(l.sgst), "igst": money(l.igst), "tax": money(l.tax),
                       "total": money(l.taxable_value + l.tax)} for l in i.lines]}


def receipt_dict(r, invoices: dict[int, tuple[str, int]]) -> dict:
    """A customer receipt (roadmap 1.6): number, customer, date, amount, what it applies to invoices (allocated) and
    what it keeps as the customer's advance (unallocated), method, reference, status, who posted it, and its
    allocations oldest first: each invoice (id, number, order), amount (negative: one undone, reverses_id naming it),
    kind (allocation, unallocation, receipt_reversal), date, and whether it still stands."""
    undone = {a.reverses_id for a in r.allocations if a.reverses_id is not None}
    return {"id": r.id, "number": r.number, "customer_id": r.customer_id, "receipt_date": r.receipt_date,
            "amount": r.amount.quantize(CENT), "allocated": (r.amount - r.unallocated).quantize(CENT)
            if r.status == "posted" else Decimal("0.00"), "unallocated": r.unallocated.quantize(CENT),
            "method": r.method, "reference": r.reference, "status": r.status, "created_by": r.created_by,
            "allocations": [{"id": a.id, "invoice_id": a.invoice_id, "invoice_number": invoices.get(a.invoice_id, (None,))[0],
                             "so_id": invoices.get(a.invoice_id, (None, None))[1], "amount": a.amount.quantize(CENT),
                             "kind": a.kind, "allocation_date": a.allocation_date, "reverses_id": a.reverses_id,
                             "standing": a.kind == "allocation" and a.id not in undone}
                            for a in sorted(r.allocations, key=lambda a: a.id)]}


def return_dict(r, so_number: str | None = None, shipment_number: str | None = None) -> dict:
    """A sales return (roadmap 1.7): number, the order and shipment it returns from, the warehouse the goods came back
    into, posting date, the cost they came back at (value), status (posted or reversed), reason, who posted it, and its
    lines (the shipment line and order line each returns, item, qty, value)."""
    return {"id": r.id, "number": r.number, "so_id": r.so_id, "so_number": so_number, "shipment_id": r.shipment_id,
            "shipment_number": shipment_number, "warehouse_id": r.warehouse_id, "posting_date": r.entry_date,
            "value": r.value.quantize(CENT), "status": r.status, "reason": r.reason, "created_by": r.created_by,
            "lines": [{"id": l.id, "shipment_line_id": l.shipment_line_id, "so_line_id": l.so_line_id,
                       "item_id": l.item_id, "qty": l.qty.quantize(Q4), "value": l.value.quantize(CENT)}
                      for l in sorted(r.lines, key=lambda l: l.id)]}
