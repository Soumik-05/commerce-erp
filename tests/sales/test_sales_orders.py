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
    client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"])
    r = client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == "Insufficient stock"
    again = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}).json()
    assert again["status"] == "draft"
    stock = {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert stock["WIDGET"] == 2                           # nothing leaked from the failed ship
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
