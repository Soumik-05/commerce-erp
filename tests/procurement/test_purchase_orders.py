"""Purchase orders: list, view, reject, cancel."""
from tests.conftest import po, user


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
