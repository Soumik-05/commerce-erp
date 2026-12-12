"""Real concurrency checks. Skipped unless TEST_DATABASE_URL points at PostgreSQL:
    TEST_DATABASE_URL=postgresql+psycopg://erp:erp@localhost/erp_test pytest tests/test_concurrency_postgres.py
"""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = pytest.mark.skipif(not (os.getenv("TEST_DATABASE_URL") or "").startswith("postgresql"),
                                reason="needs PostgreSQL (TEST_DATABASE_URL)")


def test_concurrent_approvals_cannot_bypass_vendor_limit(client, world):
    from tests.conftest import login
    w = world
    for e, role in (("pa@acme.com", "purchaser"), ("pb@acme.com", "purchaser")):
        assert client.post("/users", headers=w["h"], json={"email": e, "password": "supersecret1", "role": role}).status_code == 201
    ha, hb = login(client, "pa@acme.com"), login(client, "pb@acme.com")
    ids = [client.post("/purchase-orders", headers=ha, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "1", "unit_price": "60000"}]}).json()["id"] for _ in range(2)]  # limit is 100k
    with ThreadPoolExecutor(2) as ex:
        codes = sorted(ex.map(lambda i: client.post(f"/purchase-orders/{i}/approve", headers=hb).status_code, ids))
    assert codes == [200, 403]
