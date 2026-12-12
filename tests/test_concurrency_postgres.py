"""Real concurrency checks. Skipped unless TEST_DATABASE_URL points at PostgreSQL:
    TEST_DATABASE_URL=postgresql+psycopg://erp:erp@localhost/erp_test pytest tests/test_concurrency_postgres.py
"""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from .conftest import stock_up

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


def test_concurrent_approvals_cannot_bypass_vendor_limit(client, world):
    from .conftest import login
    w = world
    for e, role in (("pa@acme.com", "purchaser"), ("pb@acme.com", "purchaser")):
        assert client.post("/users", headers=w["h"], json={"email": e, "password": "supersecret1", "role": role}).status_code == 201
    ha, hb = login(client, "pa@acme.com"), login(client, "pb@acme.com")
    ids = [client.post("/purchase-orders", headers=ha, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "60000"}]}).json()["id"] for _ in range(2)]  # limit is 100k
    with ThreadPoolExecutor(2) as ex:
        codes = sorted(ex.map(lambda i: client.post(f"/purchase-orders/{i}/approve", headers=hb).status_code, ids))
    assert codes == [200, 403]
