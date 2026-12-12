from decimal import Decimal

from fastapi.encoders import jsonable_encoder


def out(obj):
    """JSON-safe (Decimals as strings, so money never passes through float)."""
    return jsonable_encoder(obj, custom_encoder={Decimal: str})


def po_dict(po):
    return {"id": po.id, "number": po.number, "vendor_id": po.vendor_id, "status": po.status,
            "total": po.total, "paid": po.paid, "created_by": po.created_by, "approved_by": po.approved_by,
            "approved_at": po.approved_at, "lines": [{"id": l.id, "item_id": l.item_id, "qty": l.qty,
            "unit_price": l.unit_price, "received_qty": l.received_qty} for l in po.lines]}


def so_dict(so):
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "status": so.status,
            "net_total": so.net_total, "tax_total": so.tax_total, "paid": so.paid,
            "lines": [{"item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price} for l in so.lines]}


def mo_dict(o):
    return {"id": o.id, "number": o.number, "item_id": o.item_id, "qty": o.qty,
            "status": o.status, "cost": o.cost}
