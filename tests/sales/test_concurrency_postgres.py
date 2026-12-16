"""Real concurrency checks. Skipped unless TEST_DATABASE_URL points at PostgreSQL:
    TEST_DATABASE_URL=postgresql+psycopg://erp:erp@localhost/erp_test pytest tests/test_concurrency_postgres.py
"""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from tests.conftest import assert_shipments_match_postings, make_widgets, stock_up

pytestmark = pytest.mark.skipif(not (os.getenv("TEST_DATABASE_URL") or "").startswith("postgresql"),
                                reason="needs PostgreSQL (TEST_DATABASE_URL)")


def test_parallel_ship_of_same_order_only_ships_once(client, world):
    w = world
    stock_up(client, w)
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "10"}).json()
    client.post(f"/production-orders/{mo['id']}/release", headers=w["h"])
    client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"])
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "4", "unit_price": "50"}]}).json()
    client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"])
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(
            client.post, f"/sales-orders/{so['id']}/ship", headers=w["h"]) for _ in range(8)])
    assert codes == [200] + [409] * 7
    stock = {r["sku"]: Decimal(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["WIDGET"] == 6
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    assert len(client.get(f"/sales-orders/{so['id']}/shipments", headers=w["h"]).json()) == 1   # one shipment (1.3)


def shipments_at_once(client, w, so: dict, qtys: list[str]) -> list:
    """POSTs a shipment of each qty of the order's one line, all at once; the answers."""
    line = so["lines"][0]["id"]
    with ThreadPoolExecutor(len(qtys)) as ex:
        return [f.result() for f in [ex.submit(client.post, f"/sales-orders/{so['id']}/shipments", headers=w["h"],
                                               json={"lines": [{"line_id": line, "qty": q}]}) for q in qtys]]


@pytest.mark.parametrize("qtys, shipped", [(["6", "6"], 6), (["4", "4", "4", "4"], 8)])
def test_parallel_partial_shipments_beyond_the_order_never_over_ship(client, world, qtys, shipped):
    """Roadmap 1.3: shipments of one order lock the order row first, so each sees what the earlier ones shipped: of
    shipments whose total exceeds the order, those that fit answer 201 and the rest 409, none deadlocks (409 "please
    retry"), and stock, reservation and books agree. Repeated 8 times, so a lucky interleaving cannot hide a race."""
    w = world
    stock_up(client, w, steel_qty="160", bolt_qty="320")       # 80 widgets: 8 orders of 10
    assert make_widgets(client, w, "80")[1].status_code == 200
    for _ in range(8):
        so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
             "lines": [{"item_id": w["widget"], "qty": "10", "unit_price": "50"}]}).json()
        assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
        answers = shipments_at_once(client, w, so, qtys)
        fits = shipped // int(qtys[0])
        assert sorted(r.status_code for r in answers) == [201] * fits + [409] * (len(qtys) - fits)
        assert {r.json()["error"] for r in answers if r.status_code == 409} == {"Shipment exceeds the quantity left to ship"}
        line = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()["lines"][0]
        assert (Decimal(line["shipped_qty"]), Decimal(line["to_ship"])) == (shipped, 10 - shipped)
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == "WIDGET")
    assert (Decimal(row["qty"]), Decimal(row["reserved"])) == (80 - 8 * shipped, 8 * (10 - shipped))
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    tb = {r["code"]: Decimal(r["balance"]) for r in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]}
    assert tb["1200"] == sum(Decimal(r["value"]) for r in client.get("/reports/stock", headers=w["h"]).json())
    assert_shipments_match_postings()


def test_shipments_of_two_orders_with_lines_in_opposite_order_never_deadlock(client, world):
    """R7 for shipments: each locks its stock rows in one pass sorted by (item, warehouse), then the number counter
    last. Every stock row UPDATE is slowed, so the two shipments overlap every time."""
    import sqlalchemy as sa

    from tests.conftest import APP_DB_URL
    from tests.inventory.test_lock_order_postgres import SLOW_STOCK_UPDATES
    w = world
    stock_up(client, w)

    def so(first, second):
        o = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
            "lines": [{"item_id": w[first], "qty": "2", "unit_price": "50"},
                      {"item_id": w[second], "qty": "2", "unit_price": "50"}]}).json()
        assert client.post(f"/sales-orders/{o['id']}/confirm", headers=w["h"]).status_code == 200
        return o

    orders = [(so("steel", "bolt"), so("bolt", "steel")) for _ in range(3)]
    engine = sa.create_engine(APP_DB_URL)
    with engine.begin() as c:
        c.execute(sa.text(SLOW_STOCK_UPDATES))
    engine.dispose()
    for a, b in orders:
        with ThreadPoolExecutor(2) as ex:
            answers = [f.result() for f in [ex.submit(client.post, f"/sales-orders/{o['id']}/shipments", headers=w["h"],
                       json={"lines": [{"line_id": l["id"], "qty": "1"} for l in o["lines"]]}) for o in (a, b)]]
        assert [r.status_code for r in answers] == [201, 201], [r.text for r in answers]
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    assert_shipments_match_postings()


def confirmed_codes(client, w, orders) -> list[int]:
    with ThreadPoolExecutor(len(orders)) as ex:
        return sorted(f.result().status_code for f in [ex.submit(
            client.post, f"/sales-orders/{so}/confirm", headers=w["h"]) for so in orders])


@pytest.mark.parametrize("on_hand, orders", [("1", 2), ("3", 8)])
def test_parallel_confirms_for_the_last_units_reserve_each_unit_once(client, world, on_hand, orders):
    """Roadmap 1.1: two confirms for the last unit give one 200 and one 409. Each confirm locks the stock row, so the
    later one reads what the earlier one reserved."""
    w = world
    stock_up(client, w)
    assert make_widgets(client, w, on_hand)[1].status_code == 200
    sos = [client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
           "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "50"}]}).json()["id"] for _ in range(orders)]
    n = int(on_hand)
    assert confirmed_codes(client, w, sos) == [200] * n + [409] * (orders - n)
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == "WIDGET")
    assert (Decimal(row["qty"]), Decimal(row["reserved"]), Decimal(row["available"])) == (n, n, 0)
    statuses = [client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] for so in sos]
    assert sorted(statuses) == ["confirmed"] * n + ["draft"] * (orders - n)
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_confirms_of_the_same_items_in_opposite_line_order_never_deadlock(client, world):
    """R7 for reservations: each confirm locks its stock rows in one pass sorted by (item, warehouse), whatever the
    order of its lines. Every stock row UPDATE is slowed (as in tests/inventory/test_lock_order_postgres.py), so the
    two confirms overlap every time."""
    import sqlalchemy as sa

    from tests.conftest import APP_DB_URL
    from tests.inventory.test_lock_order_postgres import SLOW_STOCK_UPDATES
    w = world
    stock_up(client, w)
    engine = sa.create_engine(APP_DB_URL)
    with engine.begin() as c:
        c.execute(sa.text(SLOW_STOCK_UPDATES))
    engine.dispose()

    def so(first, second):
        return client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
               "lines": [{"item_id": w[first], "qty": "1", "unit_price": "50"},
                         {"item_id": w[second], "qty": "1", "unit_price": "50"}]}).json()["id"]

    for _ in range(3):
        assert confirmed_codes(client, w, [so("steel", "bolt"), so("bolt", "steel")]) == [200, 200]
    rows = {r["sku"]: Decimal(r["reserved"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert (rows["STEEL"], rows["BOLT"]) == (6, 6)
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_parallel_cancels_of_one_order_release_its_reservation_once(client, world):
    """Roadmap 1.2: cancel locks the order row first, so of 8 at once one cancels and the rest see it cancelled."""
    w = world
    stock_up(client, w)
    assert make_widgets(client, w, "5")[1].status_code == 200
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "5", "unit_price": "50"}]}).json()["id"]
    assert client.post(f"/sales-orders/{so}/confirm", headers=w["h"]).status_code == 200
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(
            client.post, f"/sales-orders/{so}/cancel", headers=w["h"], json={"reason": "withdrawn"}) for _ in range(8)])
    assert codes == [200] + [409] * 7
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == "WIDGET")
    assert (Decimal(row["reserved"]), Decimal(row["available"])) == (0, 5)
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
