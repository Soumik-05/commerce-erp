from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.schemas import Line
from app.core.types import Qty, StateCode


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


CENT, Q4 = Decimal("0.01"), Decimal("0.0001")


def so_dict(so):
    """total: net plus GST; due: total less what has been paid (a payment is taken once the order is invoiced). Money
    to the cent (a new order's paid is the default 0 until it is read back). Each line gives its id, what posted
    shipments hold (shipped_qty) and what is left to ship (to_ship), roadmap 1.3."""
    total, paid = (so.net_total + so.tax_total).quantize(CENT), so.paid.quantize(CENT)
    per_line = so.tax_mode != "flat"
    split = {f"{k}_total": sum((getattr(l, k) for l in so.lines), Decimal("0")).quantize(CENT) if per_line else None
             for k in ("cgst", "sgst", "igst")}
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "warehouse_id": so.warehouse_id,
            "status": so.status, "net_total": so.net_total.quantize(CENT), "tax_total": so.tax_total.quantize(CENT),
            "total": total, "paid": paid, "due": total - paid,
            "place_of_supply": so.place_of_supply, "supply": so.supply, "tax_mode": so.tax_mode,
            "customer_gstin": so.customer_gstin, "b2b": None if not per_line else so.customer_gstin is not None,
            "price_basis": so.price_basis, **split,
            "lines": [_line(l) for l in so.lines]}


def _line(l) -> dict:
    shipped = (l.shipped_qty or Decimal("0")).quantize(Q4)   # a new line's is the default 0 until it is read back
    money = lambda v: None if v is None else v.quantize(CENT)
    return {"id": l.id, "item_id": l.item_id, "qty": l.qty.quantize(Q4), "unit_price": l.unit_price.quantize(CENT),
            "shipped_qty": shipped, "to_ship": (l.qty - shipped).quantize(Q4),
            # GST frozen on the line (roadmap 1.4); null on a flat order's lines
            "hsn_code": l.hsn_code, "gst_rate": money(l.gst_rate), "taxable_value": money(l.taxable_value),
            "cgst": money(l.cgst), "sgst": money(l.sgst), "igst": money(l.igst),
            "line_total": None if l.taxable_value is None else (l.taxable_value + l.cgst + l.sgst + l.igst).quantize(CENT)}


def shipment_dict(s):
    """A shipment: number, warehouse, posting date, cost of goods sold (value), status (posted or reversed), who posted
    it, and its lines (the order line each ships, qty and the cost it left stock with)."""
    return {"id": s.id, "number": s.number, "so_id": s.so_id, "warehouse_id": s.warehouse_id,
            "posting_date": s.entry_date, "value": s.value.quantize(CENT), "status": s.status,
            "created_by": s.created_by,
            "lines": [{"id": l.id, "so_line_id": l.so_line_id, "item_id": l.item_id, "qty": l.qty.quantize(Q4),
                       "value": l.value.quantize(CENT)} for l in s.lines]}   # as read back, also on the POST's answer


def invoice_dict(i, so_number: str | None = None) -> dict:
    """A tax invoice (roadmap 1.5): number, dates, the order, seller and buyer as frozen, place of supply, the amounts
    and its lines (description, HSN, rate, qty, unit, price, taxable value, CGST, SGST, IGST, tax)."""
    money = lambda v: None if v is None else v.quantize(CENT)
    return {"id": i.id, "number": i.number, "so_id": i.so_id, "so_number": so_number, "customer_id": i.customer_id,
            "invoice_date": i.invoice_date, "due_date": i.due_date, "tax_mode": i.tax_mode,
            "place_of_supply": i.place_of_supply, "supply": i.supply, "b2b": i.buyer_gstin is not None,
            "net_total": money(i.net_total), "cgst_total": money(i.cgst_total), "sgst_total": money(i.sgst_total),
            "igst_total": money(i.igst_total), "tax_total": money(i.tax_total), "total": money(i.total),
            "seller": {"name": i.seller_name, "address": i.seller_address, "gstin": i.seller_gstin, "state": i.seller_state},
            "buyer": {"name": i.buyer_name, "address": i.buyer_address, "gstin": i.buyer_gstin, "state": i.buyer_state},
            "created_by": i.created_by,
            "lines": [{"id": l.id, "so_line_id": l.so_line_id, "shipment_line_id": l.shipment_line_id, "item_id": l.item_id,
                       "description": l.description, "uom": l.uom, "hsn_code": l.hsn_code, "gst_rate": money(l.gst_rate),
                       "qty": l.qty.quantize(Q4), "unit_price": money(l.unit_price), "taxable_value": money(l.taxable_value),
                       "cgst": money(l.cgst), "sgst": money(l.sgst), "igst": money(l.igst), "tax": money(l.tax),
                       "total": money(l.taxable_value + l.tax)} for l in i.lines]}
