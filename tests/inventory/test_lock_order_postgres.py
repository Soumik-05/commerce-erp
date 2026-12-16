"""One lock order for every stock movement (R7). PostgreSQL only: SQLite has no row locks."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import APP_DB_URL, ON_PG

pytestmark = pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")

# Test-only, in this test's own database: every stock row UPDATE waits 0.3 s, so a transaction that updates one
# stock row and then locks the next one keeps the first locked long enough for a race to happen every time.
SLOW_STOCK_UPDATES = """
CREATE FUNCTION test_slow_stock_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM pg_sleep(0.3); RETURN NEW; END $$;
CREATE TRIGGER test_slow_stock_update BEFORE UPDATE ON stock_balances
    FOR EACH ROW EXECUTE FUNCTION test_slow_stock_update();
"""


def test_completion_and_receipt_of_the_same_items_at_once_never_deadlock(client, world):
    """KIT is made from PART and has the lower id. Completion used to lock PART (issue) and then KIT (receive); a
    receipt of both locked KIT and then PART. Run together, each waited on the other: PostgreSQL aborted one with a
    deadlock and the user got a 500. With one lock order (item, warehouse) both finish."""
    h, wh = world["h"], world["wh"]
    item = lambda sku, kind: client.post("/items", headers=h, json={"sku": sku, "name": sku, "kind": kind, "gst_rate": "18"}).json()["id"]
    kit, part = item("KIT", "finished"), item("PART", "raw")
    assert kit < part
    assert client.post("/boms", headers=h, json={"item_id": kit, "output_qty": "1", "lines": [
        {"component_id": part, "qty": "1"}]}).status_code == 201

    def approved_po(qty_kit, qty_part):
        p = client.post("/purchase-orders", headers=h, json={"vendor_id": world["vendor"], "lines": [
            {"item_id": kit, "qty": qty_kit, "unit_price": "30"}, {"item_id": part, "qty": qty_part, "unit_price": "10"}]}).json()
        assert client.post(f"/purchase-orders/{p['id']}/approve", headers=h).status_code == 200
        return p

    def receive(p):
        return client.post(f"/purchase-orders/{p['id']}/receive", headers=h, json={
            "warehouse_id": wh, "lines": [{"line_id": ln["id"], "qty": ln["qty"]} for ln in p["lines"]]})

    assert receive(approved_po("1", "10")).status_code == 200          # both stock rows exist from here on
    engine = sa.create_engine(APP_DB_URL)
    with engine.begin() as c:
        c.execute(sa.text(SLOW_STOCK_UPDATES))
    engine.dispose()

    for round_ in range(3):
        mo = client.post("/production-orders", headers=h, json={"item_id": kit, "warehouse_id": wh, "qty": "1"}).json()
        assert client.post(f"/production-orders/{mo['id']}/release", headers=h).status_code == 200
        p = approved_po("1", "1")
        with ThreadPoolExecutor(2) as ex:
            done = ex.submit(client.post, f"/production-orders/{mo['id']}/complete", headers=h)
            got = ex.submit(receive, p)
            codes = [done.result().status_code, got.result().status_code]
        assert codes == [200, 200], (round_, done.result().text, got.result().text)

    stock = {r["sku"]: Decimal(r["qty"]) for r in client.get("/reports/stock", headers=h).json()}
    assert (stock["KIT"], stock["PART"]) == (1 + 3 + 3, 10 - 3 + 3)
    assert client.get("/reports/stock-ledger/reconcile", headers=h).json()["consistent"]
    tb = {a["code"]: Decimal(a["balance"]) for a in client.get("/reports/trial-balance", headers=h).json()["accounts"]}
    value = sum(Decimal(r["value"]) for r in client.get("/reports/stock", headers=h).json())
    assert tb["1200"] == value                                            # GL inventory == stock valuation

