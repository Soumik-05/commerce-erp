"""Cross-module flows: buy, make, sell, and the books that follow."""
from decimal import Decimal

from tests.conftest import login, make_widgets, stock_up


def D(x):
    return Decimal(str(x))


def test_buy_make_sell_end_to_end(client, world):
    w = world
    stock_up(client, w)                                   # 100 steel @10, 400 bolts @1
    mo, r = make_widgets(client, w, "10")                 # uses 20 steel + 40 bolts
    assert r.status_code == 200, r.text
    assert D(r.json()["cost"]) == D("240")                # 20*10 + 40*1
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "4", "unit_price": "500"}]}).json()
    assert D(so["net_total"]) == D("2000") and D(so["tax_total"]) == D("360")
    for step in ("confirm", "ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{so['id']}/payments", headers=w["h"], json={"amount": "2360"})
    assert r.status_code == 200 and r.json()["status"] == "paid"
    pnl = client.get("/reports/profit-and-loss", headers=w["h"]).json()
    assert D(pnl["income"]) == D("2000") and D(pnl["expense"]) == D("96")   # 4 widgets * 24 cost
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()
    assert D(tb["total_debit"]) == D(tb["total_credit"])                    # books balance
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"] is True


def test_list_sales_and_production_orders(client, world):
    w = world
    stock_up(client, w)
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "1"}).json()
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "50"}]}).json()
    assert [r["id"] for r in client.get("/production-orders", headers=w["h"]).json()] == [mo["id"]]
    assert client.get(f"/production-orders/{mo['id']}", headers=w["h"]).json()["status"] == "draft"
    assert [r["id"] for r in client.get("/sales-orders?status=draft", headers=w["h"]).json()] == [so["id"]]
    assert client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()["lines"]
    assert client.get("/sales-orders/9999", headers=w["h"]).status_code == 404


# ---- finding 12: books agree with the stock ledger
def test_gl_inventory_always_equals_stock_valuation(client, world):
    w = world
    for _ in range(3):
        stock_up(client, w, steel_qty="0.3333", steel_price="1.37", bolt_qty="7.1111", bolt_price="0.43")
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "0.3"}).json()
    client.post(f"/production-orders/{mo['id']}/release", headers=w["h"])
    assert client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"]).status_code == 200
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "0.1", "unit_price": "100"}]}).json()
    for step in ("confirm", "ship"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    gl = next(D(a["balance"]) for a in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"] if a["code"] == "1200")
    sub = sum(D(r["value"]) for r in client.get("/reports/stock", headers=w["h"]).json())
    assert gl == sub


# ---- findings 13-15: limits, docs, price control, headers
def test_line_limit_and_price_control_and_headers(client, world):
    w = world
    big = {"vendor_id": w["vendor"], "lines": [{"item_id": w["steel"], "qty": "1", "unit_price": "1"}] * 201}
    assert client.post("/purchase-orders", headers=w["h"], json=big).status_code == 422
    client.post("/users", headers=w["h"], json={"email": "s@acme.com", "password": "supersecret1", "role": "sales"})
    s = login(client, "s@acme.com")
    zero = {"customer_id": w["cust"], "warehouse_id": w["wh"], "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "0"}]}
    assert client.post("/sales-orders", headers=s, json=zero).status_code == 422
    assert client.post("/sales-orders", headers=w["h"], json=zero).status_code == 201        # admin may
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
