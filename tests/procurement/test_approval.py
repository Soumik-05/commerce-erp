"""Purchase order approval: who may approve, and the approval limits."""
import pytest

from tests.conftest import login, po, user


def test_large_po_needs_admin(client, world):
    w = world
    for email, role in (("b1@acme.com", "purchaser"), ("b2@acme.com", "approver")):
        client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role})
    b1, b2 = login(client, "b1@acme.com"), login(client, "b2@acme.com")
    po = client.post("/purchase-orders", headers=b1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "20000", "unit_price": "10"}]}).json()   # 200,000 > 100,000
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=b2).status_code == 403
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200


def test_cancelled_po_stops_counting_toward_vendor_limit(client, world):
    w = world
    pa = user(client, w, "pa@acme.com", "purchaser")
    pb = user(client, w, "pb@acme.com", "approver")
    first = po(client, w, price="60000", qty="1", h=pa)
    assert client.post(f"/purchase-orders/{first['id']}/approve", headers=pb).status_code == 200
    second = po(client, w, price="60000", qty="1", h=pa)
    assert client.post(f"/purchase-orders/{second['id']}/approve", headers=pb).status_code == 403   # 120k > 100k
    assert client.post(f"/purchase-orders/{first['id']}/cancel", headers=w["h"], json={"reason": "vendor withdrew"}).status_code == 200
    assert client.post(f"/purchase-orders/{second['id']}/approve", headers=pb).status_code == 200


# ---- finding 11: split POs
def test_splitting_pos_does_not_bypass_approval_limit(client, world):
    w = world
    for e, role in (("p1@acme.com", "purchaser"), ("p2@acme.com", "approver")):
        client.post("/users", headers=w["h"], json={"email": e, "password": "supersecret1", "role": role})
    p1, p2 = login(client, "p1@acme.com"), login(client, "p2@acme.com")
    ids = [client.post("/purchase-orders", headers=p1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "9000", "unit_price": "10"}]}).json()["id"] for _ in range(3)]
    codes = [client.post(f"/purchase-orders/{i}/approve", headers=p2).status_code for i in ids]
    assert codes == [200, 403, 403]
    assert client.post(f"/purchase-orders/{ids[1]}/approve", headers=w["h"]).status_code == 200   # admin can


# ---- R6: approval needs purchase.approve (admin and the approver role); purchasers lose it
def test_purchasers_cannot_approve_or_reject_each_others_pos(client, world):
    w = world
    pa, pb = user(client, w, "pa@acme.com", "purchaser"), user(client, w, "pb@acme.com", "purchaser")
    p = po(client, w, h=pa)
    for action, body in (("approve", None), ("reject", {"reason": "not needed"})):
        r = client.post(f"/purchase-orders/{p['id']}/{action}", headers=pb, json=body)
        assert r.status_code == 403 and r.json() == {"detail": "Missing permission: purchase.approve"}
    assert client.get(f"/purchase-orders/{p['id']}", headers=pa).json()["status"] == "draft"


def test_an_approver_reads_and_decides_but_cannot_buy_or_receive(client, world):
    w = world
    buyer, appr = user(client, w, "buyer@acme.com", "purchaser"), user(client, w, "appr@acme.com", "approver")
    me = client.get("/me", headers=appr).json()
    assert me["role"] == "approver" and me["permissions"] == ["master.read", "purchase.approve", "purchase.read"]
    for path in ("/purchase-orders", "/items", "/partners?kind=vendor", "/warehouses"):
        assert client.get(path, headers=appr).status_code == 200, path
    one, two = po(client, w, h=buyer), po(client, w, h=buyer)
    r = client.post(f"/purchase-orders/{one['id']}/approve", headers=appr)
    assert r.status_code == 200 and r.json()["approved_by"] == me["id"]
    r = client.post(f"/purchase-orders/{two['id']}/reject", headers=appr, json={"reason": "duplicate order"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert client.post("/purchase-orders", headers=appr, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "1"}]}).status_code == 403
    assert client.post(f"/purchase-orders/{one['id']}/receive", headers=appr, json={"warehouse_id": w["wh"], "lines": [
        {"line_id": one["lines"][0]["id"], "qty": "1"}]}).status_code == 403
    assert client.post(f"/purchase-orders/{one['id']}/cancel", headers=appr, json={"reason": "no"}).status_code == 403


def test_no_one_approves_their_own_po_even_with_the_permission(client, world):
    """No role can both create and approve, so this rule is defence in depth; it stays, tested at the service."""
    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.core.errors import DomainError
    from app.modules.identity import service as identity
    from app.modules.procurement import service as procurement
    w = world
    p = po(client, w, h=user(client, w, "buyer@acme.com", "purchaser"))
    with SessionLocal() as db:
        creator = identity.get_user(db, p["created_by"])
        with pytest.raises(DomainError) as e:
            procurement.approve_po(db, Ctx(creator.id, creator.tenant_id, "approver"), p["id"])
    assert (e.value.status, e.value.message) == (403, "You cannot approve your own PO")
