"""Users, roles and permissions."""
from tests.conftest import login, user


def test_rbac_and_segregation_of_duties(client, world):
    w = world
    for email, role in (("buyer@acme.com", "purchaser"), ("sales@acme.com", "sales")):
        assert client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role}).status_code == 201
    buyer, sales = login(client, "buyer@acme.com"), login(client, "sales@acme.com")
    assert client.post("/items", headers=buyer, json={"sku": "X", "name": "x", "kind": "raw", "gst_rate": "18"}).status_code == 403
    assert client.post("/sales-orders", headers=buyer, json={"customer_id": 1, "warehouse_id": 1, "lines": [
        {"item_id": 1, "qty": "1", "unit_price": "1"}]}).status_code == 403
    assert client.get("/reports/audit", headers=sales).status_code == 403
    po = client.post("/purchase-orders", headers=buyer, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "1"}]}).json()
    r = client.post(f"/purchase-orders/{po['id']}/approve", headers=buyer)   # purchasers do not approve (R6)
    assert r.status_code == 403 and r.json() == {"detail": "Missing permission: purchase.approve"}
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200


def test_users_can_be_created_with_the_approver_role(client, world):
    w = world
    r = client.post("/users", headers=w["h"], json={"email": "a@acme.com", "password": "supersecret1", "role": "approver"})
    assert r.status_code == 201 and r.json()["role"] == "approver"
    r = client.post("/users", headers=w["h"], json={"email": "b@acme.com", "password": "supersecret1", "role": "boss"})
    assert r.status_code == 422 and r.json() == {
        "detail": "Role must be one of ['accountant', 'admin', 'approver', 'purchaser', 'sales', 'warehouse']"}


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
    client.post("/auth/register-tenant", json={"company": "Other", "email": "o@o.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    assert client.get("/partners", headers=login(client, "o@o.com")).json() == []   # tenant-scoped


# ---- findings 6, 7: password length, email case
def test_deactivated_user_loses_access_immediately(client, world):
    w = world
    uid = client.post("/users", headers=w["h"], json={"email": "t@acme.com", "password": "supersecret1", "role": "sales"}).json()["id"]
    h = login(client, "t@acme.com")
    assert client.get("/items", headers=h).status_code == 200
    assert client.post(f"/users/{uid}/deactivate", headers=w["h"]).status_code == 200
    assert client.get("/items", headers=h).status_code == 401
