from decimal import Decimal

from .conftest import login, signup, stock_up


def D(x):
    return Decimal(str(x))


def make_widgets(client, w, qty="10"):
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": qty}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=w["h"]).status_code == 200
    return mo, client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"])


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


def test_cannot_ship_more_than_stock_and_state_is_rolled_back(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w, "2")
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "5", "unit_price": "500"}]}).json()
    client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"])
    r = client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == "Insufficient stock"
    again = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}).json()
    assert again["status"] == "draft"
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["WIDGET"] == 2                           # nothing leaked from the failed ship
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_production_blocked_on_material_shortage(client, world):
    w = world
    stock_up(client, w, steel_qty="10", bolt_qty="400")   # only 5 widgets worth of steel
    mo, r = make_widgets(client, w, "10")
    assert r.status_code == 409 and r.json()["error"] == "Material shortage"
    short = r.json()["detail"][0]
    assert D(short["shortage"]) == D("10")
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["STEEL"] == 10 and stock["WIDGET"] == 0


def test_idempotency_key_prevents_double_posting(client, world):
    w = world
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "10", "unit_price": "10"}]}).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"])
    body = {"warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": "10"}]}
    h = {**w["h"], "Idempotency-Key": "abc-123"}
    r1 = client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json=body)
    r2 = client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json=body)   # client retry
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["STEEL"] == 10                            # received once, not twice
    r3 = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json=body)  # no key
    assert r3.status_code == 409                           # state machine also blocks it


def test_over_receipt_rejected(client, world):
    w = world
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "10", "unit_price": "10"}]}).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"])
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": "11"}]})
    assert r.status_code == 409


def test_weighted_average_cost(client, world):
    w = world
    stock_up(client, w, steel_qty="10", steel_price="10", bolt_qty="1", bolt_price="1")
    stock_up(client, w, steel_qty="10", steel_price="20", bolt_qty="1", bolt_price="1")
    rows = {r["sku"]: r for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert D(rows["STEEL"]["value"]) == D("300") and D(rows["STEEL"]["qty"]) == 20     # avg 15


def test_tenant_isolation(client, world):
    w = world
    other = signup(client, "Other Co", "boss@other.com")
    assert client.get("/items", headers=other).json() == []
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "1"}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=other).status_code == 404
    r = client.post("/purchase-orders", headers=other, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "1"}]})
    assert r.status_code == 404                            # cannot use another tenant's vendor


def test_rbac_and_segregation_of_duties(client, world):
    w = world
    for email, role in (("buyer@acme.com", "purchaser"), ("sales@acme.com", "sales")):
        assert client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role}).status_code == 201
    buyer, sales = login(client, "buyer@acme.com"), login(client, "sales@acme.com")
    assert client.post("/items", headers=buyer, json={"sku": "X", "name": "x", "kind": "raw"}).status_code == 403
    assert client.post("/sales-orders", headers=buyer, json={"customer_id": 1, "warehouse_id": 1, "lines": [
        {"item_id": 1, "qty": "1", "unit_price": "1"}]}).status_code == 403
    assert client.get("/reports/audit", headers=sales).status_code == 403
    po = client.post("/purchase-orders", headers=buyer, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "1"}]}).json()
    r = client.post(f"/purchase-orders/{po['id']}/approve", headers=buyer)   # own PO
    assert r.status_code == 403
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200


def test_large_po_needs_admin(client, world):
    w = world
    for email, role in (("b1@acme.com", "purchaser"), ("b2@acme.com", "purchaser")):
        client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role})
    b1, b2 = login(client, "b1@acme.com"), login(client, "b2@acme.com")
    po = client.post("/purchase-orders", headers=b1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "20000", "unit_price": "10"}]}).json()   # 200,000 > 100,000
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=b2).status_code == 403
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200


def test_audit_log_records_actions(client, world):
    w = world
    stock_up(client, w)
    actions = {(a["entity"], a["action"]) for a in client.get("/reports/audit?limit=200", headers=w["h"]).json()}
    assert ("purchase_order", "approve") in actions and ("purchase_order", "receive") in actions


def test_auth_rejects_bad_credentials_and_tokens(client, world):
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "wrong-password"}).status_code == 401
    assert client.get("/items", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get("/items").status_code == 401


def test_shortage_report_flags_low_stock(client, world):
    w = world
    stock_up(client, w, steel_qty="10")                    # reorder level is 50
    skus = [r["sku"] for r in client.get("/reports/shortages", headers=w["h"]).json()]
    assert "STEEL" in skus
