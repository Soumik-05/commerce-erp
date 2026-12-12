"""Stock reports."""
from tests.conftest import stock_up


def test_shortage_report_flags_low_stock(client, world):
    w = world
    stock_up(client, w, steel_qty="10")                    # reorder level is 50
    skus = [r["sku"] for r in client.get("/reports/shortages", headers=w["h"]).json()]
    assert "STEEL" in skus
