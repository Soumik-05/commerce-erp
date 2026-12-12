"""Stock valuation."""
from decimal import Decimal

from tests.conftest import stock_up


def D(x):
    return Decimal(str(x))


def test_weighted_average_cost(client, world):
    w = world
    stock_up(client, w, steel_qty="10", steel_price="10", bolt_qty="1", bolt_price="1")
    stock_up(client, w, steel_qty="10", steel_price="20", bolt_qty="1", bolt_price="1")
    rows = {r["sku"]: r for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert D(rows["STEEL"]["value"]) == D("300") and D(rows["STEEL"]["qty"]) == 20     # avg 15
