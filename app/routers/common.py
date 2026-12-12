def so_dict(so):
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "status": so.status,
            "net_total": so.net_total, "tax_total": so.tax_total, "paid": so.paid,
            "lines": [{"item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price} for l in so.lines]}
