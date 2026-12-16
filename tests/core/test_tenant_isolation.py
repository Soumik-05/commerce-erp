"""Tenant isolation across the API."""
from decimal import Decimal

from tests.conftest import login, po, signup, user


D = Decimal


def stock(client, h):
    return {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=h).json()}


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


def test_lists_are_tenant_scoped_and_permissioned(client, world):
    w = world
    po(client, w)
    other = login(client, "admin@acme.com")  # same tenant admin, sanity
    assert len(client.get("/purchase-orders", headers=other).json()) == 1
    h2 = client.post("/auth/register-tenant", json={"company": "Other", "email": "o@o.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    assert h2.status_code == 201
    assert client.get("/purchase-orders", headers=login(client, "o@o.com")).json() == []
    assert client.get("/purchase-orders/1", headers=login(client, "o@o.com")).status_code == 404
    sales = user(client, w, "s@acme.com", "sales")
    assert client.get("/purchase-orders", headers=sales).status_code == 403
    assert client.get("/sales-orders", headers=sales).status_code == 200
    assert client.get("/production-orders", headers=sales).status_code == 403
    store = user(client, w, "w@acme.com", "warehouse")
    assert client.get("/purchase-orders", headers=store).status_code == 200


# ---- findings 1-3: cross-tenant / invalid references
def test_cannot_reference_other_tenants_item_or_warehouse(client, world):
    a = world
    hb = signup(client, "B Co", "b@b.com")
    b_item = client.post("/items", json={"sku": "BSTEEL", "name": "x", "kind": "raw", "gst_rate": "18"}, headers=hb).json()["id"]
    b_wh = client.post("/warehouses", json={"code": "B", "name": "b"}, headers=hb).json()["id"]
    line = lambda item: {"vendor_id": a["vendor"], "lines": [{"item_id": item, "qty": "999", "unit_price": "1"}]}
    assert client.post("/purchase-orders", headers=a["h"], json=line(b_item)).status_code == 404
    assert client.post("/purchase-orders", headers=a["h"], json=line(987654)).status_code == 404
    po = client.post("/purchase-orders", headers=a["h"], json=line(a["steel"])).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=a["h"])
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=a["h"], json={
        "warehouse_id": b_wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "1"}]})
    assert r.status_code == 404
    assert stock(client, hb)["BSTEEL"] == 0
    so = {"customer_id": a["cust"], "warehouse_id": a["wh"], "lines": [{"item_id": b_item, "qty": "1", "unit_price": "5"}]}
    assert client.post("/sales-orders", headers=a["h"], json=so).status_code == 404
