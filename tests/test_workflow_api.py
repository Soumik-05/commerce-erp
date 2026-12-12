"""Input bounds, list/view endpoints, PO reject/cancel, error handling."""
import jwt
import pytest

from app.core.config import settings

from .conftest import login, stock_up


def po(client, w, price="10", qty="2", h=None):
    r = client.post("/purchase-orders", headers=h or w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 201, r.text
    return r.json()


def user(client, w, email, role):
    assert client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role}).status_code == 201
    return login(client, email)


@pytest.mark.parametrize("qty,price", [("1e20", "1"), ("1", "1e20"), ("1.123456789", "1"), ("1", "1.999"),
                                       ("1e14", "1"), ("NaN", "1"), ("1", "Infinity")])
def test_out_of_range_numbers_are_422_not_500(client, world, qty, price):
    r = client.post("/purchase-orders", headers=world["h"], json={"vendor_id": world["vendor"], "lines": [
        {"item_id": world["steel"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 422, r.text


def test_huge_order_total_is_422(client, world):
    r = client.post("/purchase-orders", headers=world["h"], json={"vendor_id": world["vendor"], "lines": [
        {"item_id": world["steel"], "qty": "9999999999", "unit_price": "999999999999.99"}]})
    assert r.status_code == 422 and r.json()["error"] == "Order total is too large"


def test_master_data_bounds(client, world):
    h = world["h"]
    assert client.post("/items", headers=h, json={"sku": "X", "name": "n" * 201, "kind": "raw"}).status_code == 422
    assert client.post("/items", headers=h, json={"sku": "X", "name": "n", "kind": "raw", "sale_price": "1e20"}).status_code == 422
    assert client.post("/warehouses", headers=h, json={"code": "c" * 21, "name": "n"}).status_code == 422
    assert client.post("/sales-orders/1/payments", headers=h, json={"amount": "1e20"}).status_code == 422


def test_list_and_view_purchase_orders(client, world):
    w = world
    a, b = po(client, w), po(client, w)
    client.post(f"/purchase-orders/{a['id']}/approve", headers=w["h"])
    rows = client.get("/purchase-orders", headers=w["h"]).json()
    assert [r["id"] for r in rows] == [b["id"], a["id"]]                       # newest first
    assert [r["id"] for r in client.get("/purchase-orders?status=approved", headers=w["h"]).json()] == [a["id"]]
    assert len(client.get("/purchase-orders?limit=1", headers=w["h"]).json()) == 1
    one = client.get(f"/purchase-orders/{a['id']}", headers=w["h"]).json()
    assert one["status"] == "approved" and one["lines"] and one["approved_by"]
    assert client.get("/purchase-orders/9999", headers=w["h"]).status_code == 404
    assert client.get("/purchase-orders?limit=0", headers=w["h"]).status_code == 422


def test_lists_are_tenant_scoped_and_permissioned(client, world):
    w = world
    po(client, w)
    other = login(client, "admin@acme.com")  # same tenant admin, sanity
    assert len(client.get("/purchase-orders", headers=other).json()) == 1
    h2 = client.post("/auth/register-tenant", json={"company": "Other", "email": "o@o.com", "password": "supersecret1"})
    assert h2.status_code == 201
    assert client.get("/purchase-orders", headers=login(client, "o@o.com")).json() == []
    assert client.get("/purchase-orders/1", headers=login(client, "o@o.com")).status_code == 404
    sales = user(client, w, "s@acme.com", "sales")
    assert client.get("/purchase-orders", headers=sales).status_code == 403
    assert client.get("/sales-orders", headers=sales).status_code == 200
    assert client.get("/production-orders", headers=sales).status_code == 403
    store = user(client, w, "w@acme.com", "warehouse")
    assert client.get("/purchase-orders", headers=store).status_code == 200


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


def test_reject_po(client, world):
    w = world
    p = po(client, w)
    assert client.post(f"/purchase-orders/{p['id']}/reject", headers=w["h"], json={"reason": "x"}).status_code == 422  # reason too short
    r = client.post(f"/purchase-orders/{p['id']}/reject", headers=w["h"], json={"reason": "Price too high"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert client.post(f"/purchase-orders/{p['id']}/approve", headers=w["h"]).status_code == 409
    assert client.post(f"/purchase-orders/{p['id']}/reject", headers=w["h"], json={"reason": "again"}).status_code == 409
    audit = client.get("/reports/audit", headers=w["h"]).json()
    assert any(a["action"] == "reject" and "Price too high" in str(a["detail"]) for a in audit)
    sales = user(client, w, "s@acme.com", "sales")
    assert client.post(f"/purchase-orders/{p['id']}/reject", headers=sales, json={"reason": "nope nope"}).status_code == 403


def test_cancel_po_rules(client, world):
    w = world
    mine = user(client, w, "pa@acme.com", "purchaser")
    theirs = user(client, w, "pb@acme.com", "purchaser")
    p = po(client, w, h=mine)
    assert client.post(f"/purchase-orders/{p['id']}/cancel", headers=theirs, json={"reason": "not mine"}).status_code == 403
    assert client.post(f"/purchase-orders/{p['id']}/cancel", headers=mine, json={"reason": "ordered twice"}).json()["status"] == "cancelled"
    assert client.post(f"/purchase-orders/{p['id']}/approve", headers=w["h"]).status_code == 409
    # an approved PO can be cancelled by the admin, but not once goods arrived
    q = po(client, w)
    client.post(f"/purchase-orders/{q['id']}/approve", headers=w["h"])
    ln = q["lines"][0]
    client.post(f"/purchase-orders/{q['id']}/receive", headers=w["h"], json={"warehouse_id": w["wh"], "lines": [{"line_id": ln["id"], "qty": "1"}]})
    assert client.post(f"/purchase-orders/{q['id']}/cancel", headers=w["h"], json={"reason": "too late"}).status_code == 409


def test_cancelled_po_stops_counting_toward_vendor_limit(client, world):
    w = world
    pa = user(client, w, "pa@acme.com", "purchaser")
    pb = user(client, w, "pb@acme.com", "purchaser")
    first = po(client, w, price="60000", qty="1", h=pa)
    assert client.post(f"/purchase-orders/{first['id']}/approve", headers=pb).status_code == 200
    second = po(client, w, price="60000", qty="1", h=pa)
    assert client.post(f"/purchase-orders/{second['id']}/approve", headers=pb).status_code == 403   # 120k > 100k
    assert client.post(f"/purchase-orders/{first['id']}/cancel", headers=w["h"], json={"reason": "vendor withdrew"}).status_code == 200
    assert client.post(f"/purchase-orders/{second['id']}/approve", headers=pb).status_code == 200


def test_token_without_required_claims_is_401_not_500(client, world):
    for claims in ({"tid": 1}, {"sub": "1"}, {"sub": "abc", "tid": 1}):
        tok = jwt.encode(claims, settings.secret_key, algorithm=settings.algorithm)
        r = client.get("/items", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401, (claims, r.status_code)


def test_unhandled_error_returns_json_500(client, world, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.modules.catalog import service as catalog_service

    def boom(*a, **k):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr(catalog_service, "select", boom)
    r = TestClient(app, raise_server_exceptions=False).get("/items", headers=world["h"])
    assert r.status_code == 500 and r.json()["error"] == "Internal server error"
    assert r.json()["request_id"] == r.headers["X-Request-ID"] and "secret" not in r.text


def test_request_id_is_generated_echoed_and_sanitised(client):
    r = client.get("/health")
    assert len(r.headers["X-Request-ID"]) == 32
    assert client.get("/health", headers={"X-Request-ID": "trace-1234abcd"}).headers["X-Request-ID"] == "trace-1234abcd"
    bad = client.get("/health", headers={"X-Request-ID": "x" * 200}).headers["X-Request-ID"]
    assert bad != "x" * 200 and len(bad) == 32
    assert client.get("/health").headers["X-Content-Type-Options"] == "nosniff"


def _received_po(client, w, price="10", qty="10", receive="10"):
    p = po(client, w, price=price, qty=qty)
    client.post(f"/purchase-orders/{p['id']}/approve", headers=w["h"])
    r = client.post(f"/purchase-orders/{p['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": p["lines"][0]["id"], "qty": receive}]})
    assert r.status_code == 200, r.text
    return p


def ap_balance(client, h):
    tb = client.get("/reports/trial-balance", headers=h).json()
    acct = next(a for a in tb["accounts"] if a["code"] == "2000")
    return -float(acct["balance"])  # liability: credit balance is what we owe


def test_supplier_payment_clears_accounts_payable(client, world):
    w = world
    p = _received_po(client, w)                                   # owe 100.00
    assert ap_balance(client, w["h"]) == 100.0
    r = client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "40"})
    assert r.status_code == 200 and r.json()["paid"] == "40.00"
    assert ap_balance(client, w["h"]) == 60.0
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "60.01"}).status_code == 409
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "60"}).status_code == 200
    assert ap_balance(client, w["h"]) == 0.0
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "0.01"}).status_code == 409
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_cannot_pay_for_goods_not_received_and_only_for_received_part(client, world):
    w = world
    unreceived = po(client, w)
    assert client.post(f"/purchase-orders/{unreceived['id']}/payments", headers=w["h"], json={"amount": "1"}).status_code == 409
    p = _received_po(client, w, price="10", qty="10", receive="4")      # ordered 100, received 40
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "40.01"}).status_code == 409
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=w["h"], json={"amount": "40"}).status_code == 200


def test_supplier_payment_permissions_and_idempotency(client, world):
    w = world
    p = _received_po(client, w)
    buyer = user(client, w, "pa@acme.com", "purchaser")
    acct = user(client, w, "ac@acme.com", "accountant")
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=buyer, json={"amount": "10"}).status_code == 403
    h = {**acct, "Idempotency-Key": "pay-1"}
    a = client.post(f"/purchase-orders/{p['id']}/payments", headers=h, json={"amount": "10"})
    b = client.post(f"/purchase-orders/{p['id']}/payments", headers=h, json={"amount": "10"})   # retry
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert client.get(f"/purchase-orders/{p['id']}", headers=acct).json()["paid"] == "10.00"      # paid once
    assert client.post(f"/purchase-orders/{p['id']}/payments", headers=h, json={"amount": "20"}).status_code == 422  # key reuse


def test_me_and_lookup_lists_for_the_ui(client, world):
    w = world
    me = client.get("/me", headers=w["h"]).json()
    assert me["role"] == "admin" and me["permissions"] == ["*"] and me["company"] == "Acme Mfg"
    store = user(client, w, "w@acme.com", "warehouse")
    me2 = client.get("/me", headers=store).json()
    assert me2["role"] == "warehouse" and "purchase.receive" in me2["permissions"]
    assert client.get("/me").status_code == 401
    assert [v["name"] for v in client.get("/partners?kind=vendor", headers=store).json()] == ["SteelCo"]
    assert len(client.get("/partners", headers=store).json()) == 2
    assert client.get("/partners?kind=bogus", headers=store).status_code == 422
    assert [x["code"] for x in client.get("/warehouses", headers=store).json()] == ["MAIN"]
    client.post("/auth/register-tenant", json={"company": "Other", "email": "o@o.com", "password": "supersecret1"})
    assert client.get("/partners", headers=login(client, "o@o.com")).json() == []   # tenant-scoped


def test_built_ui_is_served_from_app(tmp_path, monkeypatch):
    import importlib

    import app.main as main
    (tmp_path / "index.html").write_text("<html>ERP UI</html>")
    monkeypatch.setenv("FRONTEND_DIR", str(tmp_path))
    try:
        m = importlib.reload(main)
        from fastapi.testclient import TestClient
        c = TestClient(m.app)
        assert "ERP UI" in c.get("/app/").text
        assert c.get("/", follow_redirects=False).headers["location"] == "/app/"
        assert c.get("/app/").headers["X-Content-Type-Options"] == "nosniff"
    finally:
        monkeypatch.delenv("FRONTEND_DIR")
        importlib.reload(main)
