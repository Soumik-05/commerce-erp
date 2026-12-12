"""Purchase order approval limits."""
from tests.conftest import login, po, user


def test_large_po_needs_admin(client, world):
    w = world
    for email, role in (("b1@acme.com", "purchaser"), ("b2@acme.com", "purchaser")):
        client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role})
    b1, b2 = login(client, "b1@acme.com"), login(client, "b2@acme.com")
    po = client.post("/purchase-orders", headers=b1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "20000", "unit_price": "10"}]}).json()   # 200,000 > 100,000
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=b2).status_code == 403
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200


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


# ---- finding 11: split POs
def test_splitting_pos_does_not_bypass_approval_limit(client, world):
    w = world
    for e in ("p1@acme.com", "p2@acme.com"):
        client.post("/users", headers=w["h"], json={"email": e, "password": "supersecret1", "role": "purchaser"})
    p1, p2 = login(client, "p1@acme.com"), login(client, "p2@acme.com")
    ids = [client.post("/purchase-orders", headers=p1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "9000", "unit_price": "10"}]}).json()["id"] for _ in range(3)]
    codes = [client.post(f"/purchase-orders/{i}/approve", headers=p2).status_code for i in ids]
    assert codes == [200, 403, 403]
    assert client.post(f"/purchase-orders/{ids[1]}/approve", headers=w["h"]).status_code == 200   # admin can
