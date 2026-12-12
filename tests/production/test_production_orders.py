"""Production orders."""
from decimal import Decimal

from tests.conftest import make_widgets, stock_up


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
