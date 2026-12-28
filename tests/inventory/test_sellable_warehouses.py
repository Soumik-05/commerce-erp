"""Sellable warehouses (roadmap 1.7): returned food often cannot be sold again, so a warehouse says whether its stock is
for sale (sellable, default true; master.write changes it, audited). Stock in one that is not (a returns quarantine) is
never ordered, reserved or shipped; it can still be received or made there. A warehouse where orders hold stock is not
made non-sellable, so no reservation ever sits in one."""
from decimal import Decimal as D

import pytest

from tests.conftest import assert_returns_match_postings, signup, stock_up, user

NOT_FOR_SALE = "This warehouse's stock is not for sale"


@pytest.fixture
def w(client, world):
    stock_up(client, world)
    return world


def warehouses(client, w) -> dict:
    return {x["code"]: x for x in client.get("/warehouses", headers=w["h"]).json()}


def order(client, w, wh=None, item="steel", qty="5"):
    r = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": wh or w["wh"],
                    "lines": [{"item_id": w[item], "qty": qty, "unit_price": "20"}]})
    return r


def test_a_warehouse_is_sellable_unless_said_otherwise_and_admins_change_it_audited(client, w):
    assert warehouses(client, w)["MAIN"] == {"id": w["wh"], "code": "MAIN", "name": "Main", "sellable": True}
    q = client.post("/warehouses", headers=w["h"], json={"code": "QUAR", "name": "Quarantine", "sellable": False})
    assert q.status_code == 201
    assert warehouses(client, w)["QUAR"]["sellable"] is False
    r = client.patch(f"/warehouses/{q.json()['id']}", headers=w["h"], json={"sellable": True, "name": "Returns quarantine"})
    assert r.status_code == 200 and r.json() == {"id": q.json()["id"], "code": "QUAR", "name": "Returns quarantine",
                                                 "sellable": True}
    assert client.patch(f"/warehouses/{q.json()['id']}", headers=w["h"], json={}).status_code == 200   # nothing changes
    audit = [a for a in client.get("/reports/audit", headers=w["h"], params={"limit": 50}).json()
             if a["entity"] == "warehouse" and a["action"] == "update"]
    assert [a["detail"]["changes"] for a in audit] == [{"name": {"from": "Quarantine", "to": "Returns quarantine"},
                                                        "sellable": {"from": False, "to": True}}]
    for bad in ({"sellable": "maybe"}, {"name": ""}):
        assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json=bad).status_code == 422


def test_only_master_write_changes_a_warehouse_of_its_own_company(client, w):
    sales = user(client, w, "sales@acme.com", "sales")
    assert client.patch(f"/warehouses/{w['wh']}", headers=sales, json={"sellable": False}).status_code == 403
    assert client.get("/warehouses", headers=sales).status_code == 200
    other = signup(client, "Other Co", "boss@other.com")
    assert client.patch(f"/warehouses/{w['wh']}", headers=other, json={"sellable": False}).status_code == 404
    assert warehouses(client, w)["MAIN"]["sellable"] is True


def test_stock_not_for_sale_is_never_ordered_or_reserved(client, w):
    """A draft made while MAIN was sellable is not confirmed once it is not: 409, still a draft, nothing reserved."""
    draft = order(client, w).json()
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": False}).status_code == 200
    r = order(client, w)
    assert r.status_code == 409 and r.json() == {"error": NOT_FOR_SALE, "detail": {"warehouse_id": w["wh"]}}
    r = client.post(f"/sales-orders/{draft['id']}/confirm", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == NOT_FOR_SALE
    assert client.get(f"/sales-orders/{draft['id']}", headers=w["h"]).json()["status"] == "draft"
    assert {s["sku"]: D(s["reserved"]) for s in client.get("/reports/stock", headers=w["h"]).json()}["STEEL"] == 0
    stock_up(client, w)                                       # goods are still received into it
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": True}).status_code == 200
    assert client.post(f"/sales-orders/{draft['id']}/confirm", headers=w["h"]).status_code == 200
    assert_returns_match_postings()


def test_a_warehouse_where_orders_hold_stock_stays_sellable_until_they_ship(client, w):
    a, b = order(client, w).json(), order(client, w, qty="2").json()
    for so in (a, b):
        assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    r = client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": False, "name": "Renamed"})
    assert r.status_code == 409 and r.json() == {"error": "Orders hold stock in this warehouse",
                                                 "detail": {"so_ids": sorted([a["id"], b["id"]])}}
    assert warehouses(client, w)["MAIN"]["name"] == "Main"    # nothing changed
    assert client.post(f"/sales-orders/{a['id']}/ship", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{b['id']}/cancel", headers=w["h"], json={"reason": "not needed"}).status_code == 200
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": False}).status_code == 200
    assert_returns_match_postings()


def test_a_shipment_is_not_reversed_into_a_reservation_where_stock_is_not_for_sale(client, w):
    """Reversing a shipment reserves its quantities again at its warehouse: not one whose stock is no longer for sale."""
    so = order(client, w).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": False}).status_code == 200
    r = client.post(f"/sales-orders/{so['id']}/shipment/reverse", headers=w["h"], json={"reason": "wrong goods"})
    assert r.status_code == 409 and r.json()["error"] == NOT_FOR_SALE
    assert client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()["status"] == "shipped"
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": True}).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/shipment/reverse", headers=w["h"],
                       json={"reason": "wrong goods"}).status_code == 200
    assert_returns_match_postings()


def test_production_still_makes_goods_in_a_warehouse_not_for_sale(client, w):
    assert client.patch(f"/warehouses/{w['wh']}", headers=w["h"], json={"sellable": False}).status_code == 200
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"],
                                                                  "qty": "2"}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=w["h"]).status_code == 200
    assert client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"]).status_code == 200
