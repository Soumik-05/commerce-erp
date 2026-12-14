"""Excel imports racing each other or a goods receipt (R19). PostgreSQL only: SQLite has no row locks.

The import endpoints run the import on the event loop, so in one worker two imports never overlap; the race is
between workers. These tests run the import service in two threads with their own sessions, as two workers would,
and a test-only trigger in the test's own database holds the import's first write at a gate until the other side of
the race is in place, so the race happens the same way on every run, however loaded the machine is."""
import io
import threading
import time
from decimal import Decimal

import pytest
import sqlalchemy as sa
from openpyxl import Workbook

from tests.conftest import APP_DB_URL, ON_PG, signup

pytestmark = pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")


def book(**sheets) -> bytes:
    wb = Workbook(); wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO(); wb.save(out)
    return out.getvalue()


ITEMS = ["sku", "name", "kind", "uom", "reorder_level", "sale_price"]
FULL = book(Items=[ITEMS, ["STEEL", "Steel rod", "raw", "kg", 50, 0], ["BOLT", "Bolt", "raw", "pcs", 0, 0]],
            Partners=[["kind", "name", "gstin"], ["vendor", "SteelCo", None]],
            Warehouses=[["code", "name"], ["MAIN", "Main godown"]],
            OpeningStock=[["sku", "warehouse_code", "qty", "unit_cost"], ["STEEL", "MAIN", 100, 10], ["BOLT", "MAIN", 400, 0.5]])


GATE = 7357  # the gate's advisory lock key (advisory locks belong to one database: this test's own)


class Gate:
    """Test-only, in this test's own database: every INSERT into table waits at a gate (an advisory lock the test
    holds) until the test opens it. wait_for(n) returns once n sessions wait for an advisory lock: at the gate, or
    for the import lock. A timer opens the gate after a minute, so a regression fails the test instead of hanging."""

    def __init__(self, table):
        self.engine = sa.create_engine(APP_DB_URL)
        with self.engine.begin() as c:
            c.execute(sa.text("CREATE FUNCTION test_gate() RETURNS trigger LANGUAGE plpgsql AS $$ "
                              f"BEGIN PERFORM pg_advisory_xact_lock_shared({GATE}); RETURN NEW; END $$"))
            c.execute(sa.text(f"CREATE TRIGGER test_gate BEFORE INSERT ON {table} "
                              "FOR EACH ROW EXECUTE FUNCTION test_gate()"))
        self.lock = threading.Lock()
        self.conn = self.engine.raw_connection().driver_connection
        self.conn.autocommit = True
        self._sql("SELECT pg_advisory_lock(%s)", GATE)
        self.timer = threading.Timer(60, self.open)
        self.timer.daemon = True
        self.timer.start()

    def _sql(self, sql, *args):
        with self.conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()[0]

    def wait_for(self, n):
        deadline = time.monotonic() + 30
        while True:
            with self.lock:
                waiting = self._sql("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND "
                                    "database = (SELECT oid FROM pg_database WHERE datname = current_database())")
            if waiting >= n:
                return
            assert time.monotonic() < deadline, f"{waiting} of {n} sessions came to wait"
            time.sleep(0.02)

    def open(self):
        with self.lock:
            if self.conn is None:
                return
            self._sql("SELECT pg_advisory_unlock(%s)", GATE)
            self.conn.close()
            self.conn = None
        self.timer.cancel()
        self.engine.dispose()


def start_import(data, results, name):
    """Runs a committing import as the admin in a thread with its own session; results[name] = report or error."""
    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.modules.identity import service as identity
    from app.modules.imports import service as imports

    def run():
        with SessionLocal() as db:
            admin = identity.user_by_email(db, "admin@acme.com")
            ctx = Ctx(admin.id, admin.tenant_id, admin.role)
            try:
                results[name] = imports.run_import(db, ctx, data, commit=True)
            except Exception as e:  # noqa: BLE001  (the test inspects it)
                results[name] = e
    t = threading.Thread(target=run)
    t.start()
    return t


def test_two_commits_of_one_file_at_once_give_one_load_and_one_unchanged(client):
    h = signup(client)
    gate = Gate("items")
    results = {}
    first = start_import(FULL, results, "first")
    gate.wait_for(1)                                         # the first is writing its items, holding the import lock
    second = start_import(FULL, results, "second")
    gate.wait_for(2)                                         # the second waits for the import lock
    gate.open()
    first.join(30); second.join(30)
    for name in ("first", "second"):
        assert isinstance(results[name], dict), (name, repr(results[name]))
        assert results[name]["ok"] and results[name]["committed"], (name, results[name])
    created = lambda r: {s: v["create"] for s, v in r["sheets"].items() if v["create"]}
    assert created(results["first"]) == {"Items": 2, "Partners": 1, "Warehouses": 1, "OpeningStock": 2}
    assert created(results["second"]) == {}                  # it waited, then found everything already loaded
    assert results["second"]["sheets"]["OpeningStock"]["unchanged"] == 2
    stock = {r["sku"]: Decimal(r["qty"]) for r in client.get("/reports/stock", headers=h).json()}
    assert stock == {"STEEL": 100, "BOLT": 400}
    assert client.get("/reports/stock-ledger/reconcile", headers=h).json()["consistent"]


def test_an_import_racing_a_receipt_never_records_opening_stock_after_it(client):
    h = signup(client)
    master = book(Items=[ITEMS, ["STEEL", "Steel rod", "raw", "kg", 50, 0]],
                  Partners=[["kind", "name", "gstin"], ["vendor", "SteelCo", None]],
                  Warehouses=[["code", "name"], ["MAIN", "Main godown"]])
    r = client.post("/imports/commit", headers=h, files={"file": ("m.xlsx", master, "application/octet-stream")})
    assert r.status_code == 200 and r.json()["committed"]
    steel = client.get("/items", headers=h).json()[0]["id"]
    vendor = client.get("/partners?kind=vendor", headers=h).json()[0]["id"]
    main = client.get("/warehouses", headers=h).json()[0]["id"]
    p = client.post("/purchase-orders", headers=h, json={"vendor_id": vendor, "lines": [
        {"item_id": steel, "qty": "5", "unit_price": "10"}]}).json()
    assert client.post(f"/purchase-orders/{p['id']}/approve", headers=h).status_code == 200

    gate = Gate("warehouses")                                # the import writes a new warehouse before its stock
    opening = book(Warehouses=[["code", "name"], ["SPARE", "Spare godown"]],
                   OpeningStock=[["sku", "warehouse_code", "qty", "unit_cost"], ["STEEL", "MAIN", 100, 10]])
    results = {}
    imp = start_import(opening, results, "import")
    gate.wait_for(1)                                         # it has validated (no movement yet) and waits at the gate
    got = client.post(f"/purchase-orders/{p['id']}/receive", headers=h, json={
        "warehouse_id": main, "lines": [{"line_id": p["lines"][0]["id"], "qty": "5"}]})
    assert got.status_code == 200
    gate.open()
    imp.join(30)

    engine = sa.create_engine(APP_DB_URL)
    with engine.connect() as c:
        moves = [r[0] for r in c.execute(sa.text(
            "SELECT ref_type FROM stock_ledger WHERE item_id = :i AND warehouse_id = :w ORDER BY id"), {"i": steel, "w": main})]
        spare = c.execute(sa.text("SELECT count(*) FROM warehouses WHERE code = 'SPARE'")).scalar()
    engine.dispose()
    assert moves == ["PO_RECEIPT"], moves                    # never OPENING after another movement
    err = results["import"]
    assert getattr(err, "status", None) == 409 and "opening stock must come first" in err.message, repr(err)
    assert spare == 0                                        # all or nothing
    assert client.get("/reports/stock-ledger/reconcile", headers=h).json()["consistent"]
