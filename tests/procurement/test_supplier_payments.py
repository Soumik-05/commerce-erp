"""Supplier payments."""
from tests.conftest import po, user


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
