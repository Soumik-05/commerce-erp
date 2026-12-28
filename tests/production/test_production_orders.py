"""Production orders."""
from decimal import Decimal

from tests.conftest import make_widgets, stock_up, user


def D(x):
    return Decimal(str(x))


def test_production_blocked_on_material_shortage(client, world):
    w = world
    stock_up(client, w, steel_qty="10", bolt_qty="400")   # only 5 widgets worth of steel
    mo, r = make_widgets(client, w, "10")
    assert r.status_code == 409 and r.json()["error"] == "Material shortage"
    short = r.json()["detail"][0]
    assert D(short["shortage"]) == D("10")
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["STEEL"] == 10 and stock["WIDGET"] == 0


def test_an_order_says_where_it_is_made_and_what_it_needs(client, world):
    """The production screens show the warehouse an order takes its materials from and puts the output into."""
    w = world
    stock_up(client, w, steel_qty="10", bolt_qty="400")
    r = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "8"})
    assert r.status_code == 201, r.text
    mo = r.json()
    assert {k: mo[k] for k in ("item_id", "warehouse_id", "qty", "status", "cost")} == {
        "item_id": w["widget"], "warehouse_id": w["wh"], "qty": "8.0000", "status": "draft", "cost": "0.00"}
    assert client.get(f"/production-orders/{mo['id']}", headers=w["h"]).json() == {**mo, "can_reverse": False}  # 1.11
    assert [o["warehouse_id"] for o in client.get("/production-orders", headers=w["h"]).json()] == [w["wh"]]
    need = client.get(f"/production-orders/{mo['id']}/requirements", headers=w["h"]).json()
    assert need == [{"item_id": w["steel"], "required": "16.0000", "on_hand": "10.0000", "reserved": "0.0000",
                     "available": "10.0000", "shortage": "6.0000"},
                    {"item_id": w["bolt"], "required": "32.0000", "on_hand": "400.0000", "reserved": "0.0000",
                     "available": "400.0000", "shortage": "0"}]


def test_people_who_read_production_see_what_an_order_needs_but_cannot_change_it(client, world):
    """R15 (b): requirements only read, so production.read is enough (the accountant); a role without it is refused,
    and only production.write releases."""
    w = world
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "2"})
    assert mo.status_code == 201, mo.text
    path = f"/production-orders/{mo.json()['id']}/requirements"
    accountant, sales = user(client, w, "acct@acme.com", "accountant"), user(client, w, "sales@acme.com", "sales")
    r = client.get(path, headers=accountant)
    assert r.status_code == 200 and r.json() == client.get(path, headers=w["h"]).json() != []
    assert client.get(path, headers=sales).status_code == 403
    assert client.post(f"/production-orders/{mo.json()['id']}/release", headers=accountant).status_code == 403


def test_creating_and_releasing_an_order_take_an_idempotency_key(client, world):
    """The screens send one key per action and re-use it on a retry: a retried create makes one order, not two, and a
    retried release answers as the first did instead of "already released"."""
    w = world
    h = {**w["h"], "Idempotency-Key": "mo-new-1"}
    body = {"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "3"}
    first = client.post("/production-orders", headers=h, json=body)
    again = client.post("/production-orders", headers=h, json=body)                  # a retry
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert len(client.get("/production-orders", headers=w["h"]).json()) == 1
    assert client.post("/production-orders", headers=h, json={**body, "qty": "4"}).status_code == 422   # another body
    mo = first.json()["id"]
    hr = {**w["h"], "Idempotency-Key": "mo-release-1"}
    released = client.post(f"/production-orders/{mo}/release", headers=hr)
    assert released.status_code == 200 and released.json()["status"] == "released"
    assert client.post(f"/production-orders/{mo}/release", headers=hr).json() == released.json()
    r = client.post(f"/production-orders/{mo}/release", headers=w["h"])               # not a retry: the state machine
    assert (r.status_code, r.json()["error"]) == (409, "Cannot release an order in status released")
