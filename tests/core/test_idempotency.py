"""Idempotency keys on posting endpoints."""
from decimal import Decimal

from tests.conftest import login


def D(x):
    return Decimal(str(x))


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


# ---- finding 5: idempotency bound to the request
def test_idempotency_key_rejects_different_body_or_user(client, world):
    w = world
    mk = lambda qty: {"vendor_id": w["vendor"], "lines": [{"item_id": w["steel"], "qty": qty, "unit_price": "1"}]}
    h = {**w["h"], "Idempotency-Key": "k1"}
    r1 = client.post("/purchase-orders", headers=h, json=mk("1"))
    assert client.post("/purchase-orders", headers=h, json=mk("1")).json() == r1.json()     # true retry
    assert client.post("/purchase-orders", headers=h, json=mk("999")).status_code == 422    # different body
    client.post("/users", headers=w["h"], json={"email": "b@acme.com", "password": "supersecret1", "role": "purchaser"})
    other = {**login(client, "b@acme.com"), "Idempotency-Key": "k1"}
    assert client.post("/purchase-orders", headers=other, json=mk("1")).status_code == 422  # different user
