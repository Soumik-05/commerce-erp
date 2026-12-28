"""Roadmap 1.9 across modules: chips bought and billed, sold and invoiced, returned by customers into a quarantine, then
sent back to the supplier from there. The quarantine's average differs from the bill price (Q1): the stock leaves at
the quarantine's average, AP is reduced at the bill price, the difference goes to 5100, and the quarantine ends empty
with no value left. Books, stock, GRNI, payables, supplier advances, receivables and the GST summary all reconcile."""
from decimal import Decimal as D

from tests.conftest import (assert_receipts_reconcile, assert_returns_match_postings, assert_vendor_returns_reconcile,
                            gstin, signup)


def test_goods_returned_by_customers_go_back_to_the_supplier_from_the_quarantine(client, books_at):
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    chips = mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5", "hsn_code": "2005"})
    main = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    quar = mk("/warehouses", {"code": "QUAR", "name": "Returns quarantine", "sellable": False})
    vendor = mk("/partners", {"kind": "vendor", "name": "Pune Snacks", "gstin": gstin("27", "PQRST6789K")})
    cust = mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27"})

    def post(path, body=None, status=200):
        r = client.post(path, headers=h, json=body)
        assert r.status_code == status, r.text
        return r.json()

    def buy(qty, price):
        po = post("/purchase-orders", {"vendor_id": vendor, "lines": [{"item_id": chips, "qty": qty, "unit_price": price}]}, 201)
        post(f"/purchase-orders/{po['id']}/approve")
        post(f"/purchase-orders/{po['id']}/receive", {"warehouse_id": main, "lines": [
            {"line_id": po["lines"][0]["id"], "qty": qty}]})
        post(f"/purchase-orders/{po['id']}/bills", {"vendor_ref": f"PS-{po['id']}", "bill_date": "2026-12-16", "lines": [
            {"line_id": po["lines"][0]["id"], "qty": qty, "unit_price": price}]}, 201)
        return po, client.get(f"/purchase-orders/{po['id']}/receipts", headers=h).json()[0]

    def sell_and_take_back(qty):
        so = post("/sales-orders", {"customer_id": cust, "warehouse_id": main,
                                    "lines": [{"item_id": chips, "qty": qty, "unit_price": "25"}]}, 201)
        post(f"/sales-orders/{so['id']}/confirm")
        s = post(f"/sales-orders/{so['id']}/shipments", {"lines": [{"line_id": so["lines"][0]["id"], "qty": qty}]}, 201)
        post(f"/sales-orders/{so['id']}/shipments/{s['id']}/invoice", None, 201)
        ret = post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", {
            "lines": [{"line_id": s["lines"][0]["id"], "qty": qty}], "reason": "stale batch", "warehouse_id": quar}, 201)
        post(f"/sales-orders/{so['id']}/returns/{ret['id']}/credit-note", {}, 201)
        return ret

    first, receipt = buy("10", "10.00")              # 10 at 10.00 in MAIN
    assert sell_and_take_back("2")["value"] == "20.00"
    buy("10", "9.00")                                # MAIN: 8 at 10.00 + 10 at 9.00 = 170.00 for 18
    assert sell_and_take_back("2")["value"] == "18.89"   # at MAIN's average then
    # QUAR holds 4 worth 38.89; all 4 go back against the first PO's receipt, billed at 10.00 + 5 % GST
    r = post(f"/purchase-orders/{first['id']}/returns", {"lines": [
        {"receipt_line_id": receipt["lines"][0]["id"], "qty": "4"}], "reason": "stale batch", "warehouse_id": quar}, 201)
    dn = r["debit_note"]
    assert (r["value"], dn["net_total"], dn["cgst_total"], dn["total"], dn["cost"], dn["variance"]) == \
        ("38.89", "40.00", "1.00", "42.00", "38.89", "-1.11")
    from app.core.db import engine
    import sqlalchemy as sa
    with engine.connect() as c:
        left = c.execute(sa.text("SELECT qty, value FROM stock_balances WHERE warehouse_id = :w"), {"w": quar}).one()
    assert (D(str(left[0])), D(str(left[1]))) == (D(0), D(0))      # the quarantine ends empty, with no value left
    rows = {r["code"]: D(r["balance"]) for r in client.get("/reports/trial-balance", headers=h).json()["accounts"]}
    stock_value = sum((D(x["value"]) for x in client.get("/reports/stock", headers=h).json()), D(0))
    assert rows["1200"] == stock_value
    assert client.get("/reports/stock-ledger/reconcile", headers=h).json()["consistent"]
    gst = client.get("/reports/gst", headers=h, params={"from": "2026-12-01", "to": "2026-12-31"}).json()
    assert gst["matches"] and gst["debit_notes"]["totals"]["cgst"] == "1.00"
    pay = client.get("/reports/payables", headers=h).json()
    assert D(pay["total"]) == D(pay["account_balance"]) == D("199.50") - D("42.00")   # 105.00 + 94.50 billed
    assert client.get("/reports/supplier-advances", headers=h).json()["matches"]
    assert_vendor_returns_reconcile()
    assert_returns_match_postings()
    assert_receipts_reconcile()
