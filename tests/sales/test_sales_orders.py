"""Sales orders."""
from decimal import Decimal

from tests.conftest import make_widgets, stock_up


def D(x):
    return Decimal(str(x))


def test_cannot_ship_more_than_stock_and_state_is_rolled_back(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w, "2")
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "5", "unit_price": "500"}]}).json()
    r = client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"])     # since 1.1 confirm reserves: short here
    assert r.status_code == 409 and r.json()["error"] == "Insufficient stock"
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 409   # still a draft
    again = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}).json()
    assert again["status"] == "draft"
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["WIDGET"] == 2                           # nothing leaked from the failed ship
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_an_order_says_its_warehouse_total_and_what_is_still_unpaid(client, world):
    """For the sales screens (roadmap 0.2.8): warehouse_id, total (net plus GST) and due (total less paid)."""
    w = world
    stock_up(client, w)
    make_widgets(client, w, "2")
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}).json()
    assert (so["warehouse_id"], so["net_total"], so["tax_total"], so["total"], so["paid"], so["due"]) == \
        (w["wh"], "1000.00", "180.00", "1180.00", "0.00", "1180.00")
    for step in ("confirm", "ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/payments", headers=w["h"], json={"amount": "180"}).status_code == 200
    got = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert (got["status"], got["paid"], got["due"]) == ("invoiced", "180.00", "1000.00")
    [listed] = client.get("/sales-orders", headers=w["h"], params={"status": "invoiced"}).json()
    assert (listed["id"], listed["total"], listed["due"]) == (so["id"], "1180.00", "1000.00")
