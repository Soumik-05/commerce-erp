from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import object_session

from app.core.config import settings
from app.core.schemas import Line
from app.core.types import GstRate, Price, Qty

from .models import CYCLES, PO_CYCLE, PurchaseOrder

CENT, Q4 = Decimal("0.01"), Decimal("0.0001")
Cycle = Literal[CYCLES]   # the list filter's values: exactly the cycles the expression gives


class POIn(BaseModel):
    vendor_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


class Receipt(BaseModel):
    line_id: int
    qty: Qty


class ReceiveIn(BaseModel):
    warehouse_id: int
    lines: list[Receipt] = Field(min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None   # business date; default the company's today, never later


class BillLine(BaseModel):
    line_id: int
    qty: Qty
    unit_price: Price                       # net of GST, as on the supplier's invoice
    gst_rate: GstRate | None = None         # the invoice's rate (roadmap 1.4); default the item's, 0 if unregistered


class BillPreviewIn(BaseModel):
    """POST .../bills/preview: the lines of a bill to be (other fields of a bill are taken and ignored)."""
    lines: list[BillLine] = Field(min_length=1, max_length=settings.max_lines)


class BillIn(BaseModel):
    vendor_ref: str = Field(min_length=1, max_length=50)   # the supplier's invoice number, as on the invoice
    bill_date: date                                         # the supplier's invoice date, not in the future
    due_date: date | None = None                            # default: bill_date plus the supplier's payment terms
    lines: list[BillLine] = Field(min_length=1, max_length=settings.max_lines)
    posting_date: date | None = None                        # when it posts at once; default the company's today


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ReturnLine(BaseModel):
    receipt_line_id: int                    # a goods receipt line of the PO
    qty: Qty


class VendorReturnIn(BaseModel):
    """POST .../returns (roadmap 1.9): goods sent back to the supplier from warehouse_id (default the receipts' own)."""
    lines: list[ReturnLine] = Field(min_length=1, max_length=settings.max_lines)
    reason: str = Field(min_length=3, max_length=200)
    warehouse_id: int | None = None
    posting_date: date | None = None


class SupplierCreditIn(BaseModel):
    ref: str = Field(min_length=1, max_length=50)   # the supplier's credit note number, as on it


def po_cycle(po) -> str:
    """The PO's cycle as it stands now, changes not yet committed included (the query flushes them first)."""
    return object_session(po).scalar(select(PO_CYCLE).where(PurchaseOrder.tenant_id == po.tenant_id,
                                                            PurchaseOrder.id == po.id))


def po_dict(po, cycle: str | None = None):
    """cycle: the PO's cycle when the caller read it with the PO (a list), otherwise it is read now."""
    return {"id": po.id, "number": po.number, "vendor_id": po.vendor_id, "status": po.status,
            "cycle": cycle or po_cycle(po),
            "total": po.total, "billed": po.billed, "paid": po.paid, "debited": _money(po.debited),
            "advanced": _money(po.advanced),
            "created_by": po.created_by,
            "approved_by": po.approved_by, "approved_at": po.approved_at, "lines": [
                {"id": l.id, "item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price,
                 "received_qty": l.received_qty, "billed_qty": l.billed_qty, "returned_qty": _qty(l.returned_qty),
                 "debited_qty": _qty(l.debited_qty)} for l in po.lines]}


def receipt_dict(g, returned: dict | None = None):
    """A goods receipt; with returned ({receipt line id: qty}, roadmap 1.9) each line also says what went back since."""
    return {"id": g.id, "number": g.number, "warehouse_id": g.warehouse_id, "posting_date": g.entry_date,
            "value": g.value, "status": g.status, "created_by": g.created_by, "payable_at_receipt": g.payable_at_receipt,
            "lines": [{"id": l.id, "po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "value": l.value,
                       **({"returned_qty": _qty(returned.get(l.id, 0))} if returned is not None else {})}
                      for l in g.lines]}


def _money(v):
    return None if v is None else Decimal(v).quantize(CENT)


def _qty(v):
    return Decimal(v or 0).quantize(Q4)


def bill_line_dict(l) -> dict:
    """A bill line; GST (roadmap 1.4): rate, HSN and tax, null on lines from before 1.4."""
    return {"po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "unit_price": _money(l.unit_price),
            "value": _money(l.value), "grni_value": _money(l.grni_value),
            "held_for": l.held_for.split(",") if l.held_for else [], "hsn_code": l.hsn_code,
            "debited_qty": _qty(l.debited_qty),
            "gst_rate": _money(l.gst_rate), "cgst": _money(l.cgst), "sgst": _money(l.sgst), "igst": _money(l.igst)}


def tax_split(lines) -> dict:
    """cgst_total, sgst_total, igst_total: sums of the lines' (0 for lines without GST)."""
    return {f"{k}_total": sum((getattr(l, k) or Decimal("0") for l in lines), Decimal("0")).quantize(CENT)
            for k in ("cgst", "sgst", "igst")}


def bill_dict(b):
    """value: what is owed, net_total + tax_total (roadmap 1.4); variance compares net amounts only."""
    return {"id": b.id, "number": b.number, "po_id": b.po_id, "vendor_id": b.vendor_id, "vendor_ref": b.vendor_ref,
            "bill_date": b.bill_date, "due_date": b.due_date, "status": b.status, "value": _money(b.value),
            "net_total": _money(b.net_total), "tax_total": _money(b.tax_total), "supply": b.supply, **tax_split(b.lines),
            "variance": _money(b.variance), "posting_date": b.entry_date, "created_by": b.created_by,
            "approved_by": b.approved_by, "lines": [bill_line_dict(l) for l in b.lines]}


def preview_dict(p: dict) -> dict:
    """A bill as it would be (POST .../bills/preview): its lines, amounts and whether it would be held."""
    return {"lines": [bill_line_dict(l) for l in p["lines"]], "supply": p["supply"], "held": p["held"],
            "net_total": _money(p["net"]), "tax_total": _money(p["tax"]), "value": _money(p["total"]),
            **tax_split(p["lines"])}


def note_dict(n, view: dict | None = None) -> dict:
    """A supplier debit note (roadmap 1.9). gst_reversed: false on a line that reversed no input GST (value-only after
    the bill's last day for a GST credit note, or a bill from before GST lines); gst_note says so when a line with GST
    was value-only. view (get_note): the return's and PO's numbers, the bills, the supplier and the company."""
    from .returns import VALUE_ONLY   # noqa: PLC0415 (the message lives with the rule)
    value_only = any(not l.gst_reversed and (l.gst_rate or 0) > 0 for l in n.lines)
    d = {"id": n.id, "number": n.number, "po_id": n.po_id, "vendor_id": n.vendor_id, "return_id": n.return_id,
         "note_date": n.note_date, "net_total": n.net_total, "cgst_total": n.cgst_total, "sgst_total": n.sgst_total,
         "igst_total": n.igst_total, "tax_total": n.tax_total, "total": n.total, "cost": n.cost, "variance": n.variance,
         "ap_amount": n.ap_amount, "advance_amount": n.advance_amount, "supplier_credit_ref": n.supplier_credit_ref,
         "gst_reversed": all(l.gst_reversed for l in n.lines), "gst_note": VALUE_ONLY if value_only else None,
         "created_by": n.created_by,
         "lines": [{"id": l.id, "return_line_id": l.return_line_id, "bill_id": l.bill_id, "bill_line_id": l.bill_line_id,
                    "po_line_id": l.po_line_id, "item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price,
                    "value": l.value, "cost": l.cost, "gst_rate": _money(l.gst_rate), "supply": l.supply,
                    "cgst": l.cgst, "sgst": l.sgst, "igst": l.igst, "gst_reversed": l.gst_reversed} for l in n.lines]}
    if view:
        bills = view["bills"]
        d.update({"return_number": view["return_number"], "po_number": view["po_number"], "supplier": view["supplier"],
                  "company": view["company"]})
        for line in d["lines"]:
            b = bills.get(line["bill_id"])
            line.update({"bill_number": b.number, "vendor_ref": b.vendor_ref, "bill_date": b.bill_date} if b else {})
    return d


def vendor_return_dict(r, note=None, po_number: str | None = None) -> dict:
    """A return to vendor (roadmap 1.9) with its debit note (null when nothing it sent back was billed)."""
    return {"id": r.id, "number": r.number, "po_id": r.po_id, **({"po_number": po_number} if po_number else {}),
            "vendor_id": r.vendor_id, "warehouse_id": r.warehouse_id, "posting_date": r.entry_date, "value": r.value,
            "grni_value": r.grni_value, "status": r.status, "reason": r.reason, "created_by": r.created_by,
            "lines": [{"id": l.id, "receipt_line_id": l.receipt_line_id, "po_line_id": l.po_line_id, "item_id": l.item_id,
                       "qty": l.qty, "value": l.value, "unbilled_qty": l.unbilled_qty, "grni_value": l.grni_value}
                      for l in r.lines],
            "debit_note": note_dict(note) if note else None}
