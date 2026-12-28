"""Verifies the hardening migration, DB-level guarantees, roles and backup/restore on real PostgreSQL.
Skipped unless TEST_DATABASE_URL points at PostgreSQL (the user needs CREATE DATABASE rights)."""
import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from http.cookies import SimpleCookie

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from tests.conftest import APP_DB_URL, running_api, scratch_db_name, stock_up

URL = os.getenv("TEST_DATABASE_URL") or ""
pytestmark = pytest.mark.skipif(not URL.startswith("postgresql"), reason="needs PostgreSQL (TEST_DATABASE_URL)")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
INITIAL, HEAD = "9e9e026221c7", "head"
BEFORE_BUSINESS_DATES = "df6df6e1017d"   # the last revision before entry_date (roadmap 0.2.5)
BEFORE_BILLS = "e5269474ee36"            # the last revision before supplier bills and GRNI (roadmap 0.2.7)
# db/roles.sql creates and alters erp_app, one role for the whole server: under pytest -n these tests run on one
# worker, one after another (two at once can fail with "tuple concurrently updated").
ERP_APP_ROLE = pytest.mark.xdist_group("erp_app_role")


def plain(url):  # libpq/psql need a plain postgresql:// URL
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture
def scratch(pg_admin):
    """An empty database (named and locked like the run's others, so a crashed run's copy gets cleaned up)."""
    name = scratch_db_name()
    pg_admin.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = make_url(URL).set(database=name)
    yield url
    pg_admin.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def alembic(url, *args):
    env = {**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True)


def conn(url):
    return sa.create_engine(url).connect()


def columns(c, table) -> set[str]:
    return set(c.execute(sa.text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
                         {"t": table}).scalars())


def seed_two_tenants(c):
    """Tenants 1 and 2, each with user, item, warehouse 10 * t (user t) and accounts 1200, 2000 (ids 10 * t, + 1)."""
    for t in (1, 2):
        flat = "gst_rate" in columns(c, "tenants")                          # the flat rate goes with roadmap 1.4
        c.execute(sa.text(f"INSERT INTO tenants(id,name,po_approval_threshold{',gst_rate' if flat else ''}) "
                          f"VALUES (:i,'t',100000{',18' if flat else ''})"), {"i": t})
        c.execute(sa.text("INSERT INTO users(id,tenant_id,email,password_hash,role,active) VALUES (:i,:i,:e,'x','admin',true)"),
                  {"i": t, "e": f"admin{t}@t.example"})
        rate = ",gst_rate" if "gst_rate" in columns(c, "items") else ""     # required from roadmap 1.4
        c.execute(sa.text(f"INSERT INTO items(id,tenant_id,sku,name,kind,uom,reorder_level,sale_price{rate}) "
                          f"VALUES (:i,:t,'S','s','raw','pcs',0,0{',18' if rate else ''})"), {"i": t * 10, "t": t})
        c.execute(sa.text("INSERT INTO warehouses(id,tenant_id,code,name) VALUES (:i,:t,'W','w')"), {"i": t * 10, "t": t})
        c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (:i,:t,'1200','inv','asset'),(:j,:t,'2000','ap','liability')"), {"i": t * 10, "j": t * 10 + 1, "t": t})
    # rows the code writes take ids from the sequence (a migration adding accounts, roadmap 1.4): past the ones above
    c.execute(sa.text("SELECT setval('accounts_id_seq', 100)"))
    c.commit()


# ---------------------------------------------------------------- migration
def test_upgrade_downgrade_upgrade_and_models_match(scratch):
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    r = alembic(scratch, "check")
    assert r.returncode == 0 and "No new upgrade operations" in r.stdout + r.stderr
    assert alembic(scratch, "downgrade", "-1").returncode == 0
    assert alembic(scratch, "upgrade", HEAD).returncode == 0


def test_migration_backfills_existing_data(scratch):
    assert alembic(scratch, "upgrade", INITIAL).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name) VALUES (5,1,'vendor','v')"))
        c.execute(sa.text("INSERT INTO purchase_orders(id,tenant_id,number,vendor_id,status,total,created_by) VALUES (7,1,'PO-1',5,'draft',10,1)"))
        c.execute(sa.text("INSERT INTO po_lines(id,po_id,item_id,qty,unit_price,received_qty) VALUES (9,7,10,1,10,0)"))
        c.commit()
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT tenant_id FROM po_lines WHERE id=9")).scalar() == 1
        assert c.execute(sa.text("SELECT created_at FROM purchase_orders WHERE id=7")).scalar() is not None


def test_migration_dates_existing_postings_in_india_time_and_leaves_the_append_only_guards_on(scratch):
    """entry_date is filled from created_at, as the date in India (every company's time zone at the migration),
    without an UPDATE: the append-only triggers stay enabled throughout, and would have refused one."""
    assert alembic(scratch, "upgrade", BEFORE_BUSINESS_DATES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at) VALUES "
                          "(1,1,'OPENING',1,'','2026-11-30 18:29:59+00'),(2,2,'OPENING',2,'','2026-11-30 18:30:00+00')"))
        c.execute(sa.text("INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,"
                          "ref_id,user_id,created_at) VALUES (1,1,10,10,1,1,'OPENING',1,1,'2026-11-30 18:29:59+00'),"
                          "(2,2,20,20,1,1,'OPENING',2,2,'2026-11-30 18:30:00+00')"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr
    with conn(scratch) as c:
        nov30, dec1 = datetime.date(2026, 11, 30), datetime.date(2026, 12, 1)
        for table in ("journal_entries", "stock_ledger"):
            assert dict(c.execute(sa.text(f"SELECT id, entry_date FROM {table}")).all()) == {1: nov30, 2: dec1}
            assert c.execute(sa.text(f"SELECT is_nullable, is_generated FROM information_schema.columns WHERE "
                                     f"table_name = '{table}' AND column_name = 'entry_date'")).one() == ("NO", "NEVER")
        assert c.execute(sa.text("SELECT tenant_id, timezone FROM finance_settings ORDER BY 1")).all() == \
            [(1, "Asia/Kolkata"), (2, "Asia/Kolkata")]
        assert {e for _, e in c.execute(sa.text("SELECT tgname, tgenabled FROM pg_trigger WHERE NOT tgisinternal"))} == {"O"}
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            c.execute(sa.text("UPDATE journal_entries SET entry_date = entry_date + 1"))


def seed_received_po(c, paid):
    """Tenant 1 (seed_two_tenants first): PO 7 for 10 of item 10 at 10.00, 6 received as the code before bills posted
    it (Dr Inventory / Cr AP 60.00, with its goods receipt), paid `paid`; PO 8, approved, nothing received."""
    for statement in (
            "INSERT INTO partners(id,tenant_id,kind,name) VALUES (5,1,'vendor','v')",
            f"INSERT INTO purchase_orders(id,tenant_id,number,vendor_id,status,total,paid,created_by,created_at) VALUES "
            f"(7,1,'PO-1',5,'partially_received',100,{paid},1,now()),(8,1,'PO-2',5,'approved',50,0,1,now())",
            "INSERT INTO po_lines(id,tenant_id,po_id,item_id,qty,unit_price,received_qty) VALUES (9,1,7,10,10,10,6),"
            "(10,1,8,10,5,10,0)",
            "INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) VALUES "
            "(1,1,'PO_RECEIPT',7,'Goods received PO-1',now(),'2026-12-01',1)",
            "INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,1,10,60,0),(1,1,11,0,60)",
            "INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,ref_id,user_id,"
            "created_at,entry_date) VALUES (1,1,10,10,6,60,'PO_RECEIPT',7,1,now(),'2026-12-01')",
            "INSERT INTO goods_receipts(id,tenant_id,number,po_id,warehouse_id,entry_date,value,entry_id,status,"
            "created_by,created_at) VALUES (1,1,'GRN-00001',7,10,'2026-12-01',60,1,'posted',1,now())",
            "INSERT INTO goods_receipt_lines(id,tenant_id,receipt_id,po_line_id,item_id,qty,value,ledger_id) VALUES "
            "(1,1,1,9,10,6,60,1)"):
        c.execute(sa.text(statement))
    if paid:            # as the code before bills paid it: Dr 2000 / Cr 1000, ref the PO (supplier payments, 1.10)
        c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (12,1,'1000','cash','asset')"))
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (2,1,'SUPPLIER_PAYMENT',7,'Payment PO-1',now(),'2026-12-02',1)"))
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES "
                          "(1,2,11,:p,0),(1,2,12,0,:p)"), {"p": paid})
    c.commit()


def test_migration_counts_receipts_before_bills_as_billed_and_adds_the_accounts(scratch):
    """Receipts posted before 0.2.7 credited AP: they stay payable as before (counted as billed at their received
    value) and their quantity cannot be billed. Every company gets GRNI and Purchase Price Variance."""
    assert alembic(scratch, "upgrade", BEFORE_BILLS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_received_po(c, paid=20)
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr
    with conn(scratch) as c:
        q = lambda sql: c.execute(sa.text(sql)).all()
        assert q("SELECT id, billed_qty FROM po_lines ORDER BY id") == [(9, 6), (10, 0)]
        assert q("SELECT id, billed, paid FROM purchase_orders ORDER BY id") == [(7, 60, 20), (8, 0, 0)]
        assert q("SELECT id, payable_at_receipt FROM goods_receipts") == [(1, True)]
        assert q("SELECT tenant_id, code, type FROM accounts WHERE code IN ('2200', '5100') ORDER BY 1, 2") == [
            (1, "2200", "liability"), (1, "5100", "expense"), (2, "2200", "liability"), (2, "5100", "expense")]
        for wrong in ("UPDATE po_lines SET billed_qty = 7 WHERE id = 9", "UPDATE po_lines SET billed_qty = -1 WHERE id = 10",
                      "UPDATE purchase_orders SET paid = 60.01 WHERE id = 7"):
            with pytest.raises(sa.exc.IntegrityError, match="violates check constraint"):
                c.execute(sa.text(wrong))
            c.rollback()


def test_migration_refuses_a_po_paid_above_its_received_value(scratch):
    assert alembic(scratch, "upgrade", BEFORE_BILLS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_received_po(c, paid=60.01)
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and "PO-1 is paid above its received value" in r.stderr
    with conn(scratch) as c:                    # rolled back: still before bills
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_BILLS
        assert c.execute(sa.text("SELECT to_regclass('supplier_bills')")).scalar() is None


def test_migration_refuses_data_that_crosses_tenants_and_rolls_back(scratch):
    assert alembic(scratch, "upgrade", INITIAL).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name) VALUES (5,1,'vendor','v')"))
        c.execute(sa.text("INSERT INTO purchase_orders(id,tenant_id,number,vendor_id,status,total,created_by) VALUES (7,1,'PO-1',5,'draft',10,1)"))
        c.execute(sa.text("INSERT INTO po_lines(id,po_id,item_id,qty,unit_price,received_qty) VALUES (9,7,20,1,10,0)"))  # tenant 2's item
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and "fk_po_lines_item_id" in r.stderr
    assert INITIAL in alembic(scratch, "current").stdout + alembic(scratch, "current").stderr  # nothing half-applied



BEFORE_RESERVATIONS = "3b57f85e781f"   # the last revision before stock reservations (roadmap 1.1)
RESERVATIONS = "4c2d9e7a1b30"          # stock reservations


def seed_orders(c, orders, on_hand="10"):
    """Tenant 1's customer 5, a third user (3) and on_hand of item 10 at warehouse 10; then orders: (id, status,
    [(line id, qty)], {audit action: user}), each line of item 10, sold from warehouse 10."""
    c.execute(sa.text("INSERT INTO users(id,tenant_id,email,password_hash,role,active) VALUES (3,1,'s@t.example','x','sales',true)"))
    c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name) VALUES (5,1,'customer','c')"))
    c.execute(sa.text("INSERT INTO stock_balances(tenant_id,item_id,warehouse_id,qty,value) VALUES (1,10,10,:q,100)"), {"q": on_hand})
    for so, status, lines, audit in orders:
        c.execute(sa.text("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,tax_total,"
                          "paid,created_at) VALUES (:so,1,:n,5,10,:s,0,0,0,now())"), {"so": so, "n": f"SO-{so}", "s": status})
        for line, qty in lines:
            c.execute(sa.text("INSERT INTO so_lines(id,tenant_id,so_id,item_id,qty,unit_price) VALUES (:l,1,:so,10,:q,1)"),
                      {"l": line, "so": so, "q": qty})
        for action, user in audit.items():
            c.execute(sa.text("INSERT INTO audit_log(tenant_id,user_id,entity,entity_id,action,detail,created_at) "
                              "VALUES (1,:u,'sales_order',:so,:a,'{}',now())"), {"u": user, "so": so, "a": action})
    c.commit()


def test_migration_reserves_the_stock_of_every_confirmed_order(scratch):
    """Roadmap 1.1: orders confirmed before reservations existed get theirs, one row per line, by the user who
    confirmed the order (the audit log), or who created it when no confirmation was recorded. Others get none."""
    assert alembic(scratch, "upgrade", BEFORE_RESERVATIONS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_orders(c, [(1, "confirmed", [(1, "4")], {"create": 1, "confirm": 3}),
                        (2, "confirmed", [(2, "3"), (3, "2")], {"create": 1}),
                        (3, "shipped", [(4, "5")], {"create": 1, "confirm": 1, "ship": 1}),
                        (4, "draft", [(5, "50")], {"create": 3})])
    r = alembic(scratch, "upgrade", RESERVATIONS)   # its shipped order has no postings: 1.3's migration refuses that
    assert r.returncode == 0, r.stderr
    with conn(scratch) as c:
        q = lambda sql: [tuple(row) for row in c.execute(sa.text(sql)).all()]
        assert q("SELECT tenant_id, item_id, warehouse_id, ref_type, ref_id, line_id, qty_delta, kind, user_id "
                 "FROM stock_reservations ORDER BY id") == [
            (1, 10, 10, "SO", 1, 1, 4, "RESERVE", 3), (1, 10, 10, "SO", 2, 2, 3, "RESERVE", 1),
            (1, 10, 10, "SO", 2, 3, 2, "RESERVE", 1)]
        assert q("SELECT item_id, warehouse_id, qty, reserved FROM stock_balances ORDER BY id") == [(10, 10, 10, 9)]
        indexes = {row[0] for row in c.execute(sa.text("SELECT indexname FROM pg_indexes WHERE tablename = 'stock_reservations'"))}
        assert {"ix_stock_reservations_ref", "ix_stock_reservations_item"} <= indexes
    assert alembic(scratch, "downgrade", BEFORE_RESERVATIONS).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('stock_reservations')")).scalar() is None


@pytest.mark.parametrize("orders, refusal", [
    ([(1, "confirmed", [(1, "8")], {"create": 1, "confirm": 1}), (2, "confirmed", [(2, "3")], {"create": 3})],
     "item 10 at warehouse 10 of company 1: 10.0000 on hand, 11.0000 confirmed (SO-1, SO-2)"),
    ([(1, "confirmed", [(1, "1")], {})],
     "confirmed sales orders with no recorded author: SO-1 of company 1"),
], ids=["more confirmed than on hand", "no author"])
def test_migration_refuses_confirmed_orders_it_cannot_reserve_and_changes_nothing(scratch, orders, refusal):
    assert alembic(scratch, "upgrade", BEFORE_RESERVATIONS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_orders(c, orders)
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and refusal in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_RESERVATIONS
        assert c.execute(sa.text("SELECT to_regclass('stock_reservations')")).scalar() is None


BEFORE_SHIPMENTS = "8f3a6b2c5d71"   # the last revision before shipment documents (roadmap 1.3)
BEFORE_INVOICES = "c971c9c9199f"    # the last revision before invoice documents (roadmap 1.5)


class Seq:
    """Ids for rows written by hand, above any the seed uses."""
    def __init__(self):
        self.n = 100

    def __call__(self):
        self.n += 1
        return self.n


def seed_shipped(c, ids, tenant, so, status, lines, runs):
    """A sales order of company `tenant` (its customer, warehouse and item 10 * tenant, user tenant) with its shipments
    posted as the code before 1.3 posted them: per run, one SO_SHIP movement per line (qty, value 2.50 a unit) and one
    entry Dr 5000 / Cr 1200 for their value (none when it is 0: an entry with no lines, R10), and when the run is
    reversed, their exact opposites. lines: [(line id, qty)]; runs: [{"day", "reversed", optional "qtys" (what each
    movement ships), "cogs" (the entry's amount), "entry" (False: no entry)}]."""
    t, item, wh = tenant, 10 * tenant, 10 * tenant
    c.execute(sa.text("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,tax_total,"
                      "paid,created_at) VALUES (:so,:t,:n,:c,:wh,:s,0,0,0,now())"),
              {"so": so, "t": t, "n": f"SO-{so}", "c": 5 + t, "wh": wh, "s": status})
    for line, qty in lines:
        c.execute(sa.text("INSERT INTO so_lines(id,tenant_id,so_id,item_id,qty,unit_price) VALUES (:l,:t,:so,:i,:q,1)"),
                  {"l": line, "t": t, "so": so, "i": item, "q": qty})
    for run in runs:
        qtys = run.get("qtys") or [q for _, q in lines]
        values = [Decimal(q) * Decimal("2.50") for q in qtys]
        moves = []
        for q, v in zip(qtys, values):
            moves.append(ids())
            c.execute(sa.text("INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,"
                              "ref_id,user_id,created_at,entry_date) VALUES (:id,:t,:i,:wh,:q,:v,'SO_SHIP',:so,:t,now(),:d)"),
                      {"id": moves[-1], "t": t, "i": item, "wh": wh, "q": -Decimal(q), "v": -v, "so": so, "d": run["day"]})
        cogs = Decimal(run.get("cogs", sum(values, Decimal("0"))))
        entries = []
        if run.get("entry", True):
            entries.append(ids())
            post_entry(c, entries[-1], t, so, run["day"], cogs)
        if run.get("reversed"):
            for m, q, v in zip(moves, qtys, values):
                c.execute(sa.text("INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,"
                                  "ref_type,ref_id,user_id,created_at,entry_date,reverses_id) VALUES "
                                  "(:id,:t,:i,:wh,:q,:v,'SO_SHIP',:so,:t,now(),:d,:m)"),
                          {"id": ids(), "t": t, "i": item, "wh": wh, "q": Decimal(q), "v": v, "so": so, "d": run["day"],
                           "m": m})
            for e in entries:
                post_entry(c, ids(), t, so, run["day"], cogs, reverses=e)


def post_entry(c, entry_id, t, so, day, cogs, reverses=None):
    c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id,"
                      "reverses_id) VALUES (:id,:t,'SO_SHIP',:so,'',now(),:d,:t,:r)"),
              {"id": entry_id, "t": t, "so": so, "d": day, "r": reverses})
    if cogs:
        dr, cr = ("5000", "1200") if reverses is None else ("1200", "5000")
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) "
                          "SELECT :t, :e, id, CASE WHEN code = :dr THEN :v ELSE 0 END, CASE WHEN code = :cr THEN :v ELSE 0 END "
                          "FROM accounts WHERE tenant_id = :t AND code IN ('5000', '1200')"),
                  {"t": t, "e": entry_id, "dr": dr, "cr": cr, "v": cogs})


def seed_customers(c):
    for t in (1, 2):
        c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name) VALUES (:i,:t,'customer','c')"), {"i": 5 + t, "t": t})
        c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (:i,:t,'5000','cogs','expense')"),
                  {"i": 10 * t + 2, "t": t})


def test_migration_backfill_of_shipments(scratch):
    """Roadmap 1.3: each SO_SHIP posting made before shipment documents becomes one, reversed ones included, numbered
    per company and financial year (April to March) in date order, the counters continuing from them; shipped_qty is
    what the order's posted shipment holds. A zero-value shipment (an entry with no lines, R10) is one too."""
    assert alembic(scratch, "upgrade", BEFORE_SHIPMENTS).returncode == 0
    ids = Seq()
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_shipped(c, ids, 1, 1, "invoiced", [(1, "4")], [{"day": "2026-03-31"}])
        seed_shipped(c, ids, 1, 2, "shipped", [(2, "3"), (3, "2")],   # two lines of one item; shipped, reversed, shipped
                     [{"day": "2026-11-01", "reversed": True}, {"day": "2026-11-03"}])
        seed_shipped(c, ids, 1, 3, "confirmed", [(4, "1")], [{"day": "2026-11-02", "reversed": True}])
        seed_shipped(c, ids, 1, 4, "draft", [(5, "9")], [])
        seed_shipped(c, ids, 2, 6, "paid", [(7, "6")], [{"day": "2026-11-01"}])
        c.commit()
    with conn(scratch) as c:   # a zero-value shipment: a movement at no cost, an entry with no lines
        c.execute(sa.text("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,"
                          "tax_total,paid,created_at) VALUES (5,1,'SO-5',6,10,'shipped',0,0,0,now())"))
        c.execute(sa.text("INSERT INTO so_lines(id,tenant_id,so_id,item_id,qty,unit_price) VALUES (6,1,5,10,1,0)"))
        c.execute(sa.text("INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,"
                          "ref_id,user_id,created_at,entry_date) VALUES (900,1,10,10,-1,0,'SO_SHIP',5,1,now(),'2026-11-04')"))
        post_entry(c, 901, 1, 5, "2026-11-04", Decimal("0"))
        c.commit()
    # up to the revision before invoices (1.5): these invoiced and paid orders have no invoice entries, which 1.5's
    # migration rightly refuses (tested in test_invoice_migration_refuses_orders_it_cannot_record)
    r = alembic(scratch, "upgrade", BEFORE_INVOICES)
    assert r.returncode == 0, r.stderr
    with conn(scratch) as c:
        q = lambda sql: [tuple(row) for row in c.execute(sa.text(sql)).all()]
        got = q("SELECT tenant_id, number, so_id, warehouse_id, entry_date::text, value, status, created_by FROM shipments "
                "ORDER BY tenant_id, number")
        assert got == [
            (1, "SH-2025-26-00001", 1, 10, "2026-03-31", Decimal("10.00"), "posted", 1),
            (1, "SH-2026-27-00001", 2, 10, "2026-11-01", Decimal("12.50"), "reversed", 1),
            (1, "SH-2026-27-00002", 3, 10, "2026-11-02", Decimal("2.50"), "reversed", 1),
            (1, "SH-2026-27-00003", 2, 10, "2026-11-03", Decimal("12.50"), "posted", 1),
            (1, "SH-2026-27-00004", 5, 10, "2026-11-04", Decimal("0.00"), "posted", 1),
            (2, "SH-2026-27-00001", 6, 20, "2026-11-01", Decimal("15.00"), "posted", 2)]
        assert q("SELECT l.so_line_id, l.qty, l.value FROM shipment_lines l JOIN shipments s ON s.id = l.shipment_id "
                 "WHERE s.number = 'SH-2026-27-00003' AND s.tenant_id = 1 ORDER BY l.so_line_id") == [
            (2, Decimal("3"), Decimal("7.50")), (3, Decimal("2"), Decimal("5.00"))]
        assert q("SELECT id, shipped_qty FROM so_lines ORDER BY id") == [
            (1, 4), (2, 3), (3, 2), (4, 0), (5, 0), (6, 1), (7, 6)]
        assert q("SELECT tenant_id, prefix, last FROM doc_counters WHERE prefix LIKE 'SH-%' ORDER BY 1, 2") == [
            (1, "SH-2025-26", 1), (1, "SH-2026-27", 4), (2, "SH-2026-27", 1)]
        # every SO_SHIP posting that is not a reversal is one shipment's, as the code keeps it from now on
        assert q("SELECT m.id FROM stock_ledger m WHERE m.ref_type = 'SO_SHIP' AND m.reverses_id IS NULL AND NOT EXISTS "
                 "(SELECT 1 FROM shipment_lines l WHERE l.ledger_id = m.id)") == []
        assert q("SELECT e.id FROM journal_entries e WHERE e.ref_type = 'SO_SHIP' AND e.reverses_id IS NULL AND NOT EXISTS "
                 "(SELECT 1 FROM shipments s WHERE s.entry_id = e.id)") == []
        with pytest.raises(sa.exc.IntegrityError, match="ck_so_lines_shipped"):
            c.execute(sa.text("UPDATE so_lines SET shipped_qty = 5 WHERE id = 1"))
    assert alembic(scratch, "downgrade", BEFORE_SHIPMENTS).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('shipments')")).scalar() is None
        assert c.execute(sa.text("SELECT count(*) FROM doc_counters WHERE prefix LIKE 'SH-%'")).scalar() == 0


@pytest.mark.parametrize("orders, refusal", [
    ([(1, "shipped", [(1, "4"), (2, "1")], [{"day": "2026-11-01", "qtys": ["4"]}])],
     "SO-1 of company 1: 1 shipment movements for 2 lines"),
    ([(1, "shipped", [(1, "4")], [{"day": "2026-11-01", "entry": False}])],
     "SO-1 of company 1: 1 shipments of stock but 0 shipment entries"),
    ([(1, "shipped", [(1, "4")], [{"day": "2026-11-01", "qtys": ["3"]}])],
     "SO-1 of company 1, shipment 1: items or quantities differ from the order's lines"),
    ([(1, "shipped", [(1, "4")], [{"day": "2026-11-01", "cogs": "9.00"}])],
     "SO-1 of company 1, shipment 1: its entry's cost of goods sold 9.00 is not its stock value 10.00"),
    ([(1, "shipped", [(1, "4")], [])], "SO-1 of company 1 (shipped): 0 shipments not reversed"),
    ([(1, "confirmed", [(1, "4")], [{"day": "2026-11-01"}])], "SO-1 of company 1 (confirmed): 1 shipments not reversed"),
    ([(1, "shipped", [(1, "4")], [{"day": "2026-11-01"}, {"day": "2026-11-02", "reversed": True}])],
     "SO-1 of company 1 (shipped): 1 shipments not reversed, not its last"),
], ids=["movements per line", "no entry", "quantities", "entry amount", "shipped with none", "confirmed with one",
        "open run not last"])
def test_migration_refuses_shipments_it_cannot_map_and_changes_nothing(scratch, orders, refusal):
    assert alembic(scratch, "upgrade", BEFORE_SHIPMENTS).returncode == 0
    ids = Seq()
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        for so, status, lines, runs in orders:
            seed_shipped(c, ids, 1, so, status, lines, runs)
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and refusal in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_SHIPMENTS
        assert c.execute(sa.text("SELECT to_regclass('shipments')")).scalar() is None


def test_migration_downgrade_refuses_an_order_shipped_in_parts_and_changes_nothing(scratch):
    assert alembic(scratch, "upgrade", BEFORE_SHIPMENTS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_shipped(c, Seq(), 1, 1, "shipped", [(1, "4")], [{"day": "2026-11-01"}])
        c.commit()
    assert alembic(scratch, "upgrade", "f8f4a6ec807e").returncode == 0
    with conn(scratch) as c:
        c.execute(sa.text("UPDATE so_lines SET shipped_qty = 1 WHERE id = 1"))   # as a partial shipment leaves it
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_SHIPMENTS)
    assert r.returncode != 0 and "sales orders shipped in parts: SO-1 of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == "f8f4a6ec807e"


def test_partially_shipped_status_and_its_downgrade_refusal(scratch):
    """Roadmap 1.3: sales_orders.status takes 'partially_shipped'; a downgrade would refuse such orders, so it stops,
    listing them, and changes nothing."""
    assert alembic(scratch, "upgrade", "9285800a2d3d").returncode == 0     # the revision whose downgrade this tests
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_shipped(c, Seq(), 1, 1, "partially_shipped", [(1, "4")], [])
        c.commit()
    r = alembic(scratch, "downgrade", "-1")
    assert r.returncode != 0 and "partially shipped sales orders: SO-1 of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT status FROM sales_orders WHERE id = 1")).scalar() == "partially_shipped"
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == "9285800a2d3d"   # unchanged
        with pytest.raises(sa.exc.IntegrityError, match="ck_sales_orders_status"):
            c.execute(sa.text("UPDATE sales_orders SET status = 'part_shipped' WHERE id = 1"))


BEFORE_GST = "9285800a2d3d"   # the head before roadmap 1.4's GST master data


def test_gst_master_data_migration_backfills_rates_states_and_gstins(scratch):
    """Roadmap 1.4: every item gets its company's flat rate (new orders of old items charge what they did) and no HSN;
    a partner's GSTIN is trimmed and upper-cased, blanks become NULL, and a valid one gives the partner its state;
    companies have no GSTIN yet. Then the database refuses what the code never writes."""
    from app.core.gst import gstin_check_char
    ka = "29ABCDE1234F1Z" + gstin_check_char("29ABCDE1234F1Z")
    assert alembic(scratch, "upgrade", BEFORE_GST).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("UPDATE tenants SET gst_rate = 5 WHERE id = 2"))
        for pid, t, name, g in ((31, 1, "lower", " 27aapfu0939f1zv "), (32, 1, "spaced", ka[:6] + " " + ka[6:]),
                                (33, 1, "blank", "  "), (34, 2, "none", None)):
            c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name,gstin) VALUES (:i,:t,'customer',:n,:g)"),
                      {"i": pid, "t": t, "n": name, "g": g})
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT id, gst_rate, hsn_code FROM items ORDER BY id")).all() == [
            (10, Decimal("18.00"), None), (20, Decimal("5.00"), None)]
        assert c.execute(sa.text("SELECT id, gstin, state_code FROM partners ORDER BY id")).all() == [
            (31, "27AAPFU0939F1ZV", "27"), (32, ka, "29"), (33, None, None), (34, None, None)]
        assert c.execute(sa.text("SELECT gstin, gst_state_code FROM tenants ORDER BY id")).all() == [(None, None)] * 2
        for constraint, statement in (
                ("ck_items_gst_rate", "UPDATE items SET gst_rate = 40.01 WHERE id = 10"),
                ("ck_items_gst_rate", "UPDATE items SET gst_rate = -1 WHERE id = 10"),
                ("ck_items_hsn_code", "UPDATE items SET hsn_code = '12345' WHERE id = 10"),
                ("ck_items_hsn_code", "UPDATE items SET hsn_code = '19O5' WHERE id = 10"),
                ("not-null", "UPDATE items SET gst_rate = NULL WHERE id = 10"),
                ("ck_partners_gstin", "UPDATE partners SET gstin = '27aapfu0939f1zv' WHERE id = 31"),
                ("ck_partners_state_code", "UPDATE partners SET state_code = '25' WHERE id = 34"),
                ("ck_partners_gstin_state", "UPDATE partners SET state_code = '29' WHERE id = 31"),
                ("ck_tenants_gstin", "UPDATE tenants SET gstin = 'NOT-A-GSTIN-123' WHERE id = 1"),
                ("ck_tenants_gst_state_code", "UPDATE tenants SET gst_state_code = '99' WHERE id = 1"),
                ("ck_tenants_gstin_state", "UPDATE tenants SET gstin = '27AAPFU0939F1ZV', gst_state_code = '29' WHERE id = 1"),
                ("ck_tenants_gstin_state", "UPDATE tenants SET gstin = '27AAPFU0939F1ZV' WHERE id = 1")):
            with pytest.raises(sa.exc.IntegrityError, match=constraint if constraint != "not-null" else "null value"):
                c.execute(sa.text(statement))
            c.rollback()
        c.execute(sa.text("UPDATE tenants SET gstin = '27AAPFU0939F1ZV', gst_state_code = '27' WHERE id = 1"))
        c.commit()
    assert alembic(scratch, "downgrade", BEFORE_GST).returncode == 0
    with conn(scratch) as c:
        assert "gst_rate" not in columns(c, "items") and "state_code" not in columns(c, "partners")
        assert c.execute(sa.text("SELECT gstin FROM partners WHERE id = 31")).scalar() == "27AAPFU0939F1ZV"


def test_gst_master_data_migration_refuses_rates_and_gstins_it_cannot_hold_and_changes_nothing(scratch):
    assert alembic(scratch, "upgrade", BEFORE_GST).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("UPDATE tenants SET gst_rate = 50 WHERE id = 2"))
        for pid, name, g in ((31, "checksum", "27AAPFU0939F1ZW"), (32, "junk", "GST-PENDING"), (33, "good", " 27aapfu0939f1zv ")):
            c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name,gstin) VALUES (:i,1,'vendor',:n,:g)"),
                      {"i": pid, "n": name, "g": g})
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0
    for says in ("flat GST rate outside 0 to 40: company 2 (50.00)",
                 "partner 31 'checksum' of company 1: '27AAPFU0939F1ZW' (This GSTIN's check character is wrong)",
                 "partner 32 'junk' of company 1: 'GST-PENDING' (A GSTIN has 15 characters)", "Nothing was changed"):
        assert says in r.stderr, r.stderr[-2000:]
    assert "partner 33" not in r.stderr
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_GST
        assert c.execute(sa.text("SELECT gstin FROM partners WHERE id = 33")).scalar() == " 27aapfu0939f1zv "
        assert "gst_rate" not in columns(c, "items")


BEFORE_GST_SALES = "06fe3e419b47"   # the head before roadmap 1.4's GST accounts and per-line tax on orders
GST_ACCOUNTS = [("1401", "Input CGST", "asset"), ("1402", "Input SGST/UTGST", "asset"), ("1403", "Input IGST", "asset"),
                ("2101", "Output CGST", "liability"), ("2102", "Output SGST/UTGST", "liability"),
                ("2103", "Output IGST", "liability")]
ORDER = ("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,tax_total,paid,created_at"
         "{cols}) VALUES (:i,1,:n,6,10,'confirmed',100,18,0,now(){vals})")


def test_gst_sales_migration_adds_the_accounts_and_keeps_existing_orders_flat(scratch):
    """Every company gets the six GST accounts (one that has a code already keeps it); orders made before keep their
    flat tax: tax_mode flat, no place of supply, no per-line tax; the company's flat rate goes. The downgrade refuses
    while an order has per-line tax, and otherwise brings the flat rate back."""
    assert alembic(scratch, "upgrade", BEFORE_GST_SALES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        c.execute(sa.text("INSERT INTO accounts(tenant_id,code,name,type) VALUES (2,'1401','ITC CGST','asset')"))
        c.execute(sa.text(ORDER.format(cols="", vals="")), {"i": 5, "n": "SO-5"})
        c.execute(sa.text("INSERT INTO so_lines(id,tenant_id,so_id,item_id,qty,unit_price) VALUES (50,1,5,10,1,100)"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-2000:]
    with conn(scratch) as c:
        got = c.execute(sa.text("SELECT tenant_id, code, name, type FROM accounts WHERE code LIKE '14%' OR code LIKE '210%' "
                                "ORDER BY tenant_id, code")).all()
        assert got == [(1, *a) for a in GST_ACCOUNTS] + [(2, "1401", "ITC CGST", "asset")] + [(2, *a) for a in GST_ACCOUNTS[1:]]
        assert c.execute(sa.text("SELECT tax_mode, price_basis, place_of_supply, supply FROM sales_orders")).one() == \
            ("flat", "exclusive", None, None)
        assert c.execute(sa.text("SELECT gst_rate, taxable_value, cgst, sgst, igst FROM so_lines")).one() == (None,) * 5
        assert "gst_rate" not in columns(c, "tenants")
        for constraint, statement in (
                ("ck_sales_orders_gst", "UPDATE sales_orders SET tax_mode = 'line' WHERE id = 5"),
                ("ck_sales_orders_tax_mode", "UPDATE sales_orders SET tax_mode = 'none', place_of_supply = '27', "
                                             "supply = 'intra' WHERE id = 5"),
                ("ck_sales_orders_place_of_supply", "UPDATE sales_orders SET tax_mode = 'line', place_of_supply = '25', "
                                                    "supply = 'inter' WHERE id = 5"),
                ("ck_so_lines_gst", "UPDATE so_lines SET gst_rate = 5 WHERE id = 50"),
                ("ck_so_lines_gst_split", "UPDATE so_lines SET gst_rate = 5, taxable_value = 100, cgst = 2.5, sgst = 2.4, "
                                          "igst = 0 WHERE id = 50"),
                ("ck_so_lines_gst_split", "UPDATE so_lines SET gst_rate = 5, taxable_value = 100, cgst = 2.5, sgst = 2.5, "
                                          "igst = 5 WHERE id = 50"),
                ("ck_so_lines_gst_rate", "UPDATE so_lines SET gst_rate = 41, taxable_value = 100, cgst = 0, sgst = 0, "
                                         "igst = 41 WHERE id = 50")):
            with pytest.raises(sa.exc.IntegrityError, match=constraint):
                c.execute(sa.text(statement))
            c.rollback()
    assert alembic(scratch, "downgrade", BEFORE_GST_SALES).returncode == 0       # no per-line order: it goes back
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT gst_rate FROM tenants ORDER BY id")).scalars().all() == [Decimal("18.00")] * 2
        assert c.execute(sa.text("SELECT count(*) FROM accounts WHERE code LIKE '210%'")).scalar() == 0
        assert c.execute(sa.text("SELECT name FROM accounts WHERE tenant_id = 2 AND code = '1401'")).scalar() == "ITC CGST"
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        c.execute(sa.text(ORDER.format(cols=",tax_mode,place_of_supply,supply", vals=",'line','27','intra'")),
                  {"i": 6, "n": "SO-6"})
        c.commit()
        head = c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
    r = alembic(scratch, "downgrade", BEFORE_GST_SALES)
    assert r.returncode != 0 and "sales orders with per-line GST: SO-6 of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:   # the whole downgrade is one transaction: it ends where it started
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == head


def test_gst_sales_migration_refuses_an_account_code_taken_by_another_type_and_changes_nothing(scratch):
    assert alembic(scratch, "upgrade", BEFORE_GST_SALES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("INSERT INTO accounts(tenant_id,code,name,type) VALUES (1,'2101','Loan','asset')"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0
    assert "accounts with a GST account's code and another type: 2101 (asset) of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_GST_SALES
        assert c.execute(sa.text("SELECT count(*) FROM accounts WHERE code IN ('1401', '2102')")).scalar() == 0


BEFORE_GST_BILLS = "cd3fe082c42f"   # the head before roadmap 1.4's GST on supplier bills


def test_gst_bills_migration_keeps_existing_bills_without_gst_and_its_downgrade_refuses_bills_with_it(scratch):
    """A held bill from before carried no GST: its net is its value, its tax 0, no supply, lines without tax. The
    database then holds value = net + tax; the downgrade refuses (listing them, changing nothing) while a bill has GST."""
    assert alembic(scratch, "upgrade", BEFORE_GST_BILLS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        c.execute(sa.text("INSERT INTO partners(id,tenant_id,kind,name) VALUES (5,1,'vendor','v')"))
        c.execute(sa.text("INSERT INTO purchase_orders(id,tenant_id,number,vendor_id,status,total,created_by) "
                          "VALUES (7,1,'PO-1',5,'received',10,1)"))
        c.execute(sa.text("INSERT INTO po_lines(id,tenant_id,po_id,item_id,qty,unit_price,received_qty,billed_qty) "
                          "VALUES (70,1,7,10,1,10,1,1)"))
        c.execute(sa.text("INSERT INTO supplier_bills(id,tenant_id,number,po_id,vendor_id,vendor_ref,vendor_ref_key,"
                          "bill_date,due_date,status,value,created_by,created_at) VALUES "
                          "(9,1,'BILL-1',7,5,'A1','A1','2026-12-01','2026-12-31','held',10,1,now())"))
        c.execute(sa.text("INSERT INTO supplier_bill_lines(id,tenant_id,bill_id,po_line_id,item_id,qty,unit_price,value) "
                          "VALUES (90,1,9,70,10,1,10,10)"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT value, net_total, tax_total, supply FROM supplier_bills")).one() == \
            (Decimal("10.00"), Decimal("10.00"), Decimal("0.00"), None)
        assert c.execute(sa.text("SELECT gst_rate, cgst, sgst, igst FROM supplier_bill_lines")).one() == (None,) * 4
        for constraint, statement in (
                ("ck_supplier_bills_gross", "UPDATE supplier_bills SET tax_total = 1 WHERE id = 9"),
                ("ck_supplier_bills_supply", "UPDATE supplier_bills SET supply = 'both' WHERE id = 9"),
                ("ck_supplier_bill_lines_gst", "UPDATE supplier_bill_lines SET gst_rate = 5 WHERE id = 90"),
                ("ck_supplier_bill_lines_gst_split", "UPDATE supplier_bill_lines SET gst_rate = 5, cgst = 0.25, "
                                                     "sgst = 0.24, igst = 0 WHERE id = 90")):
            with pytest.raises(sa.exc.IntegrityError, match=constraint):
                c.execute(sa.text(statement))
            c.rollback()
        c.execute(sa.text("UPDATE supplier_bills SET net_total = 9.50, tax_total = 0.50, supply = 'intra' WHERE id = 9"))
        c.commit()
        head = c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
    r = alembic(scratch, "downgrade", BEFORE_GST_BILLS)
    assert r.returncode != 0 and "supplier bills with GST: BILL-1 of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:   # the whole downgrade is one transaction: it ends where it started
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == head


def test_orders_keep_the_customers_gstin_backfilled_for_per_line_orders_only(scratch):
    """Roadmap 1.4: B2B or B2C is the customer's GSTIN when the order was made. Per-line orders get their customer's
    GSTIN; flat orders (before 1.4, reported apart) none."""
    assert alembic(scratch, "upgrade", "421085c4a89c").returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        c.execute(sa.text("UPDATE partners SET gstin = '27AAPFU0939F1ZV', state_code = '27' WHERE id = 6"))
        c.execute(sa.text(ORDER.format(cols="", vals="")), {"i": 5, "n": "SO-5"})                 # flat
        c.execute(sa.text(ORDER.format(cols=",tax_mode,place_of_supply,supply", vals=",'line','27','intra'")),
                  {"i": 6, "n": "SO-6"})
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT number, customer_gstin FROM sales_orders ORDER BY id")).all() == [
            ("SO-5", None), ("SO-6", "27AAPFU0939F1ZV")]
        with pytest.raises(sa.exc.IntegrityError, match="ck_sales_orders_customer_gstin"):
            c.execute(sa.text("UPDATE sales_orders SET customer_gstin = 'not-a-gstin' WHERE id = 6"))


def test_addresses_start_empty_for_existing_companies_and_partners(scratch):
    """Roadmap 1.5: the company and partners get an optional address; existing rows have none."""
    assert alembic(scratch, "upgrade", "b7d78b168355").returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        c.commit()
    assert alembic(scratch, "upgrade", "c971c9c9199f").returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT address FROM tenants")).scalars().all() == [None, None]
        assert c.execute(sa.text("SELECT address FROM partners")).scalars().all() == [None, None]
    assert alembic(scratch, "downgrade", "b7d78b168355").returncode == 0
    with conn(scratch) as c:
        assert "address" not in columns(c, "tenants") and "address" not in columns(c, "partners")


def seed_invoiced_line_order(c):
    """At BEFORE_INVOICES, as 1.3 and 1.4's code wrote it: order 7 of company 1, 3 x 33.33 at 5 % within the state,
    shipped as 1 then 2 (two posted shipments), invoiced once for the whole order (Dr 1100 104.99 / Cr 4000 99.99 /
    Cr 2101 2.50 / Cr 2102 2.50, dated 2026-12-05), 15 days' terms."""
    for i, code, typ in ((40, "1100", "asset"), (41, "4000", "income"), (42, "2101", "liability"), (43, "2102", "liability")):
        c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (:i,1,:c,:c,:t)"), {"i": i, "c": code, "t": typ})
    c.execute(sa.text("UPDATE partners SET state_code = '27', payment_terms_days = 15 WHERE id = 6"))
    c.execute(sa.text("UPDATE tenants SET gstin = '27AAPFU0939F1ZV', gst_state_code = '27' WHERE id = 1"))
    c.execute(sa.text("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,tax_total,"
                      "paid,created_at,tax_mode,place_of_supply,supply) VALUES (7,1,'SO-7',6,10,'invoiced',99.99,5.00,0,"
                      "now(),'line','27','intra')"))
    c.execute(sa.text("INSERT INTO so_lines(id,tenant_id,so_id,item_id,qty,unit_price,shipped_qty,gst_rate,taxable_value,"
                      "cgst,sgst,igst) VALUES (70,1,7,10,3,33.33,3,5,99.99,2.50,2.50,0)"))
    for n, qty in ((1, 1), (2, 2)):
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (:e,1,'SO_SHIP',7,'',now(),:d,1)"), {"e": 700 + n, "d": f"2026-12-0{n}"})
        c.execute(sa.text("INSERT INTO stock_ledger(id,tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,ref_id,"
                          "user_id,created_at,entry_date) VALUES (:m,1,10,10,:q,0,'SO_SHIP',7,1,now(),:d)"),
                  {"m": 710 + n, "q": -qty, "d": f"2026-12-0{n}"})
        c.execute(sa.text("INSERT INTO shipments(id,tenant_id,number,so_id,warehouse_id,entry_date,value,entry_id,status,"
                          "created_by,created_at) VALUES (:s,1,:num,7,10,:d,0,:e,'posted',1,now())"),
                  {"s": 720 + n, "num": f"SH-2026-27-0000{n}", "d": f"2026-12-0{n}", "e": 700 + n})
        c.execute(sa.text("INSERT INTO shipment_lines(id,tenant_id,shipment_id,so_line_id,item_id,qty,value,ledger_id) "
                          "VALUES (:l,1,:s,70,10,:q,0,:m)"), {"l": 730 + n, "s": 720 + n, "q": qty, "m": 710 + n})
    c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                      "VALUES (750,1,'INVOICE',7,'Invoice SO-7',now(),'2026-12-05',1)"))
    for account, dr, cr in ((40, "104.99", "0"), (41, "0", "99.99"), (42, "0", "2.50"), (43, "0", "2.50")):
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,750,:a,:d,:c)"),
                  {"a": account, "d": dr, "c": cr})


def test_invoice_migration_records_each_earlier_invoice_with_the_remainder_rule(scratch):
    """Roadmap 1.5: an order invoiced before invoice documents gets one invoice for its entry, a line per posted
    shipment line: the first shipment's chip taxed on its own (33.33: 0.83 + 0.83), the last taking the rest of the
    line's frozen tax (66.66: 1.67 + 1.67), so the invoice equals its entry; numbered INV-26-27-000001, due 15 days
    after its date, the counter set. Then the database holds it: never changed, its shipments never reversed."""
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-3000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT number, so_id, invoice_date::text, due_date::text, tax_mode, supply, net_total, "
                                 "cgst_total, sgst_total, total, entry_id, seller_gstin, buyer_name, created_by "
                                 "FROM invoices")).one() == (
            "INV-26-27-000001", 7, "2026-12-05", "2026-12-20", "line", "intra", Decimal("99.99"), Decimal("2.50"),
            Decimal("2.50"), Decimal("104.99"), 750, "27AAPFU0939F1ZV", "c", 1)
        assert [tuple(r) for r in c.execute(sa.text(
            "SELECT shipment_line_id, qty, taxable_value, cgst, sgst, igst, tax FROM invoice_lines ORDER BY id")).all()] == [
            (731, Decimal("1.0000"), Decimal("33.33"), Decimal("0.83"), Decimal("0.83"), Decimal("0.00"), Decimal("1.66")),
            (732, Decimal("2.0000"), Decimal("66.66"), Decimal("1.67"), Decimal("1.67"), Decimal("0.00"), Decimal("3.34"))]
        assert c.execute(sa.text("SELECT last FROM doc_counters WHERE tenant_id = 1 AND prefix = 'INV-26-27'")).scalar() == 1
        assert c.execute(sa.text("SELECT status FROM sales_orders WHERE id = 7")).scalar() == "invoiced"
        for statement, says in (("UPDATE invoices SET total = 0", "append-only"),
                                ("UPDATE shipments SET status = 'reversed' WHERE id = 721", "is invoiced: it is not reversed")):
            with pytest.raises(sa.exc.DBAPIError, match=says):
                c.execute(sa.text(statement))
            c.rollback()
    assert alembic(scratch, "downgrade", BEFORE_INVOICES).returncode == 0          # one invoice per invoiced order
    with conn(scratch) as c:
        assert "invoices" not in sa.inspect(c).get_table_names()


def test_invoice_migration_turns_flat_orders_into_invoices_and_closes_r25(scratch):
    """The natural path from before shipment documents: a flat order invoiced in March (financial year 2025-26) and a
    zero order invoiced in November, each with its entry. The flat one's invoice takes its net and tax; the zero one is
    paid (R25); numbers run per financial year."""
    assert alembic(scratch, "upgrade", BEFORE_SHIPMENTS).returncode == 0
    ids = Seq()
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        for i, code, typ in ((40, "1100", "asset"), (41, "4000", "income"), (42, "2100", "liability")):
            c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (:i,1,:c,:c,:t)"), {"i": i, "c": code, "t": typ})
        seed_shipped(c, ids, 1, 1, "invoiced", [(1, "4")], [{"day": "2026-03-30"}])
        c.execute(sa.text("UPDATE sales_orders SET net_total = 4.00, tax_total = 0.72 WHERE id = 1"))
        seed_shipped(c, ids, 1, 2, "invoiced", [(2, "1")], [{"day": "2026-11-01"}])          # at price 0: nothing due
        c.execute(sa.text("UPDATE so_lines SET unit_price = 0 WHERE id = 2"))
        for so, day, lines in ((1, "2026-03-31", ((40, "4.72", "0"), (41, "0", "4.00"), (42, "0", "0.72"))), (2, "2026-11-02", ())):
            e = ids()
            c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                              "VALUES (:e,1,'INVOICE',:so,'',now(),:d,1)"), {"e": e, "so": so, "d": day})
            for account, dr, cr in lines:
                c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,:e,:a,:d,:c)"),
                          {"e": e, "a": account, "d": dr, "c": cr})
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-3000:]
    with conn(scratch) as c:
        assert [tuple(r) for r in c.execute(sa.text("SELECT number, so_id, tax_mode, net_total, tax_total, total FROM invoices "
                                                    "ORDER BY id")).all()] == [
            ("INV-25-26-000001", 1, "flat", Decimal("4.00"), Decimal("0.72"), Decimal("4.72")),
            ("INV-26-27-000001", 2, "flat", Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))]
        assert [tuple(r) for r in c.execute(sa.text("SELECT gst_rate, cgst, taxable_value, tax FROM invoice_lines ORDER BY id")).all()] \
            == [(None, None, Decimal("4.00"), Decimal("0.72")), (None, None, Decimal("0.00"), Decimal("0.00"))]
        assert c.execute(sa.text("SELECT id, status FROM sales_orders ORDER BY id")).all() == [(1, "invoiced"), (2, "paid")]


def test_invoice_migration_refuses_orders_it_cannot_record(scratch):
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.execute(sa.text("UPDATE sales_orders SET net_total = 99.98 WHERE id = 7"))      # its entry is not its total
        c.execute(sa.text("INSERT INTO sales_orders(id,tenant_id,number,customer_id,warehouse_id,status,net_total,tax_total,"
                          "paid,created_at) VALUES (8,1,'SO-8',6,10,'paid',0,0,0,now())"))               # no entry
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0
    for says in ("SO-7 of company 1: its invoice entry debits 104.99 to receivables, not its total 104.98",
                 "SO-8 of company 1 is paid with 0 invoice entries", "Nothing was changed"):
        assert says in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_INVOICES


def test_invoice_migration_downgrade_refuses_an_order_with_several_invoices(scratch):
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:                                 # a second invoice of the order, as 1.5's code may write
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (760,1,'INVOICE',7,'',now(),'2026-12-06',1)"))
        c.execute(sa.text("INSERT INTO invoices (tenant_id, number, so_id, customer_id, invoice_date, due_date, tax_mode, "
                          "place_of_supply, supply, net_total, cgst_total, sgst_total, igst_total, tax_total, total, entry_id, "
                          "seller_name, buyer_name, created_at) VALUES (1, 'INV-26-27-000002', 7, 6, '2026-12-06', "
                          "'2026-12-06', 'line', '27', 'intra', 0, 0, 0, 0, 0, 0, 760, 't', 'c', now())"))
        c.commit()
        head = c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
    r = alembic(scratch, "downgrade", BEFORE_INVOICES)
    assert r.returncode != 0 and "several, or not fully invoiced): SO-7 of company 1" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == head


BEFORE_ORDER_INVOICED = "d34e8007dbb1"   # the last revision before orders kept their invoiced amounts (roadmap 1.5)


def test_order_invoiced_amounts_are_backfilled_from_the_invoices(scratch):
    """The order invoiced before 1.5 gets invoiced = its invoice's total and each line invoiced_qty = what its invoice
    lines bill; nothing is cancelled. The database then refuses a payment above what is invoiced and an invoiced
    quantity above what shipped."""
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-3000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT invoiced, paid FROM sales_orders WHERE id = 7")).one() == (Decimal("104.99"), 0)
        assert c.execute(sa.text("SELECT invoiced_qty, cancelled_qty FROM so_lines WHERE id = 70")).one() == (
            Decimal("3.0000"), 0)
        for statement, says in (("UPDATE sales_orders SET paid = 105 WHERE id = 7", "ck_sales_orders_paid"),
                                ("UPDATE so_lines SET invoiced_qty = 4 WHERE id = 70", "ck_so_lines_shipped"),
                                ("UPDATE so_lines SET cancelled_qty = 1 WHERE id = 70", "ck_so_lines_shipped")):
            with pytest.raises(sa.exc.IntegrityError, match=says):
                c.execute(sa.text(statement))
            c.rollback()


def test_order_invoiced_amounts_migration_refuses_overpaid_orders_and_changes_nothing(scratch):
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    assert alembic(scratch, "upgrade", BEFORE_ORDER_INVOICED).returncode == 0
    with conn(scratch) as c:
        c.execute(sa.text("UPDATE sales_orders SET paid = 200 WHERE id = 7"))           # by hand: more than invoiced
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0
    for says in ("SO-7 of company 1 is paid 200.00, more than its invoices' 104.99", "Nothing was changed"):
        assert says in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_ORDER_INVOICED
        assert "invoiced" not in columns(c, "sales_orders")


def test_order_invoiced_amounts_downgrade_refuses_a_cancelled_rest(scratch):
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:                                   # 4 ordered, 3 shipped, the rest cancelled (1.5)
        c.execute(sa.text("UPDATE so_lines SET qty = 4, cancelled_qty = 1 WHERE id = 70"))
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_ORDER_INVOICED)
    assert r.returncode != 0 and "with a cancelled rest, which the earlier schema cannot hold: SO-7 of company 1" in r.stderr, \
        r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() != BEFORE_ORDER_INVOICED
        c.execute(sa.text("UPDATE so_lines SET qty = 3, cancelled_qty = 0 WHERE id = 70"))
        c.commit()
    assert alembic(scratch, "downgrade", BEFORE_ORDER_INVOICED).returncode == 0
    with conn(scratch) as c:
        assert "cancelled_qty" not in columns(c, "so_lines") and "invoiced" not in columns(c, "sales_orders")

# ---------------------------------------------------------------- DB-enforced guarantees
BEFORE_CHECKS = "9baa26e9dbe6"   # the head before R11's three migrations


BEFORE_RECEIPTS = "e1b64841bcd6"    # the last revision before customer receipts (roadmap 1.6)


def seed_payments(c, payments):
    """At BEFORE_RECEIPTS, on the invoiced order 7 (104.99, invoiced 2026-12-05): customer payments as the code before
    1.6 posted them, PAYMENT entries (ref the order) Dr 1000 / Cr 1100, and when reversed their exact opposite; the
    order's paid is what stands. payments: [(entry id, day, amount, reversed on (a day) or None, user)]."""
    c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (44,1,'1000','cash','asset')"))
    paid = Decimal("0")
    for entry, day, amount, reversed_on, by in payments:
        for e, d, rev, cash, ar in ((entry, day, None, amount, 0), (entry + 1, reversed_on, entry, 0, amount)):
            if d is None:
                continue
            c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id,"
                              "reverses_id) VALUES (:e,1,'PAYMENT',7,'Payment SO-7',now(),:d,:u,:r)"),
                      {"e": e, "d": d, "u": by, "r": rev})
            for account, dr, cr in ((44, cash, ar), (40, ar, cash)):
                c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) "
                                  "VALUES (1,:e,:a,:d,:c)"), {"e": e, "a": account, "d": dr, "c": cr})
        if reversed_on is None:
            paid += Decimal(amount)
    c.execute(sa.text("UPDATE sales_orders SET paid = :p, status = CASE WHEN :p = invoiced THEN 'paid' ELSE status END "
                      "WHERE id = 7"), {"p": paid})


def at_receipts(scratch, payments):
    assert alembic(scratch, "upgrade", BEFORE_INVOICES).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_customers(c)
        seed_invoiced_line_order(c)
        c.commit()
    assert alembic(scratch, "upgrade", BEFORE_RECEIPTS).returncode == 0
    with conn(scratch) as c:
        seed_payments(c, payments)
        c.commit()


def test_customer_payments_become_receipts_applied_to_their_invoices(scratch):
    """Roadmap 1.6: each payment from before receipts becomes one, numbered in date order, dated and posted by its own
    PAYMENT entry (kept as it is), method other, applied to its order's invoice; the reversed one is a reversed receipt
    whose allocation was undone on the reversal's date. The invoice's balance holds what stands, the order's paid is
    unchanged, 2300 is every company's and starts at 0, and the counter continues."""
    at_receipts(scratch, [(800, "2026-12-06", "50.00", None, 1), (802, "2026-12-07", "20.00", "2026-12-08", 1),
                          (804, "2026-12-09", "30.00", None, None)])
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-3000:]
    with conn(scratch) as c:
        receipts = c.execute(sa.text("SELECT number, customer_id, receipt_date::text, amount, unallocated, method, status, "
                                     "entry_id, created_by FROM customer_receipts ORDER BY id")).all()
        assert receipts == [("RC-26-27-000001", 6, "2026-12-06", Decimal("50.00"), 0, "other", "posted", 800, 1),
                            ("RC-26-27-000002", 6, "2026-12-07", Decimal("20.00"), 0, "other", "reversed", 802, 1),
                            ("RC-26-27-000003", 6, "2026-12-09", Decimal("30.00"), 0, "other", "posted", 804, None)]
        rows = c.execute(sa.text("SELECT r.number, a.kind, a.amount, a.allocation_date::text, a.reverses_id IS NOT NULL "
                                 "FROM receipt_allocations a JOIN customer_receipts r ON r.id = a.receipt_id ORDER BY a.id")).all()
        assert rows == [("RC-26-27-000001", "allocation", Decimal("50.00"), "2026-12-06", False),
                        ("RC-26-27-000002", "allocation", Decimal("20.00"), "2026-12-07", False),
                        ("RC-26-27-000003", "allocation", Decimal("30.00"), "2026-12-09", False),
                        ("RC-26-27-000002", "receipt_reversal", Decimal("-20.00"), "2026-12-08", True)]
        assert c.execute(sa.text("SELECT total, allocated FROM invoice_balances")).all() == [(Decimal("104.99"), Decimal("80.00"))]
        assert c.execute(sa.text("SELECT paid, status FROM sales_orders WHERE id = 7")).one() == (Decimal("80.00"), "invoiced")
        assert c.execute(sa.text("SELECT tenant_id FROM accounts WHERE code = '2300' AND type = 'liability' "
                                 "ORDER BY tenant_id")).scalars().all() == [1, 2]
        assert c.execute(sa.text("SELECT last FROM doc_counters WHERE prefix = 'RC-26-27' AND tenant_id = 1")).scalar() == 3
        assert c.execute(sa.text("SELECT count(*) FROM journal_entries WHERE ref_type = 'PAYMENT'")).scalar() == 4
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            c.execute(sa.text("UPDATE receipt_allocations SET amount = 1"))
        c.rollback()
        with pytest.raises(sa.exc.IntegrityError, match="ck_invoice_balances_allocated"):
            c.execute(sa.text("UPDATE invoice_balances SET allocated = 105"))
        c.rollback()
    assert alembic(scratch, "downgrade", BEFORE_RECEIPTS).returncode == 0      # no receipt posted since: it goes back
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('customer_receipts')")).scalar() is None
        assert c.execute(sa.text("SELECT paid FROM sales_orders WHERE id = 7")).scalar() == Decimal("80.00")
        assert c.execute(sa.text("SELECT count(*) FROM accounts WHERE code = '2300'")).scalar() == 0


BEFORE_RETURNS = "b31bc2f075ef"    # the last revision before sales returns and sellable warehouses (roadmap 1.7)


def test_returns_migration_keeps_every_warehouse_sellable_and_goes_back_only_without_returns(scratch):
    """Roadmap 1.7: existing warehouses stay for sale, order lines have returned nothing; the downgrade refuses while a
    return's posting exists (the earlier schema cannot read it), changing nothing, and goes back once there is none."""
    at_receipts(scratch, [(800, "2026-12-06", "50.00", None, 1)])
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        assert set(c.execute(sa.text("SELECT sellable FROM warehouses")).scalars()) == {True}
        assert set(c.execute(sa.text("SELECT returned_qty FROM so_lines")).scalars()) == {Decimal("0")}
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (900,1,'SO_RETURN',7,'Return SR-26-27-000001',now(),'2026-12-10',1)"))
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_RETURNS)
    assert r.returncode != 0 and "1 rows of company 1" in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('sales_returns')")).scalar() is not None
        c.execute(sa.text("ALTER TABLE journal_entries DISABLE TRIGGER USER"))     # by hand: a scratch database
        c.execute(sa.text("DELETE FROM journal_entries WHERE id = 900"))
        c.execute(sa.text("ALTER TABLE journal_entries ENABLE TRIGGER USER"))
        c.commit()
    assert alembic(scratch, "downgrade", BEFORE_RETURNS).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('sales_returns')")).scalar() is None
        assert "sellable" not in columns(c, "warehouses") and "returned_qty" not in columns(c, "so_lines")


@pytest.mark.parametrize("change, refusal", [
    ("UPDATE sales_orders SET paid = 60 WHERE id = 7", "SO-7 of company 1: paid 60.00, its standing payments 50.00"),
    ("UPDATE journal_lines SET credit = 49, debit = 0 WHERE entry_id = 800 AND account_id = 40",
     "payment entry 800 of company 1 (SO-7) is not Dr 1000 / Cr 1100 of one positive amount"),
    ("UPDATE journal_entries SET entry_date = '2026-12-04' WHERE id = 800",
     "payment entry 800 of SO-7 of company 1: its order's invoices dated on or before 2026-12-04 leave 50.00 of it with no invoice"),
], ids=["paid is not the payments", "not cash against receivables", "before any invoice"])
def test_receipts_migration_refuses_payments_it_cannot_record_and_changes_nothing(scratch, change, refusal):
    at_receipts(scratch, [(800, "2026-12-06", "50.00", None, 1)])
    with conn(scratch) as c:
        c.execute(sa.text("ALTER TABLE journal_lines DISABLE TRIGGER USER"))   # by hand, as data that went wrong
        c.execute(sa.text("ALTER TABLE journal_entries DISABLE TRIGGER USER"))
        c.execute(sa.text(change))
        c.execute(sa.text("ALTER TABLE journal_lines ENABLE TRIGGER USER"))
        c.execute(sa.text("ALTER TABLE journal_entries ENABLE TRIGGER USER"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and refusal in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_RECEIPTS
        assert c.execute(sa.text("SELECT to_regclass('customer_receipts')")).scalar() is None
        assert c.execute(sa.text("SELECT count(*) FROM accounts WHERE code = '2300'")).scalar() == 0


def test_receipts_downgrade_refuses_receipts_posted_since(scratch):
    at_receipts(scratch, [])
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:                                   # a receipt as 1.6 posts it: a RECEIPT entry
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (900,1,'RECEIPT',1,'Receipt',now(),'2026-12-10',1)"))
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_RECEIPTS)
    assert r.returncode != 0 and "receipt entries posted since 1.6, which the earlier schema cannot read: 1 of company 1" \
        in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() != BEFORE_RECEIPTS
        assert c.execute(sa.text("SELECT to_regclass('customer_receipts')")).scalar() is not None


@pytest.mark.parametrize("bad, refusal", [
    (["INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) VALUES "
      "(1,1,'OPENING',1,'',now(),'2026-12-01',1)",
      "INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,1,10,5,5)"],
     "journal entry 1 has a line with both a debit and a credit, or with neither"),
    (["UPDATE items SET kind = 'service' WHERE id = 10",
      "INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date) VALUES "
      "(1,1,'MANUAL',1,'',now(),'2026-12-01')"],
     "values the code does not write: items.kind 'service' (1 row), journal_entries.ref_type 'MANUAL' (1 row)"),
    (["INSERT INTO audit_log(tenant_id,user_id,entity,entity_id,action,detail,created_at) VALUES "
      "(1,2,'e',1,'a','{}',now()),(3,1,'e',1,'a','{}',now())"],
     "rows naming a user who is not a user of their company: audit_log.user_id (2 rows); "
     "audit rows of a company that does not exist: 1"),
], ids=["one-sided journal lines", "allowed values", "user and company keys"])
def test_r11_migrations_refuse_data_the_stricter_schema_cannot_hold_and_change_nothing(scratch, bad, refusal):
    """R11: each migration counts the rows its constraints would refuse first, and stops with a clear message,
    changing nothing (append-only rows cannot be edited; someone must find out who wrote them)."""
    assert alembic(scratch, "upgrade", BEFORE_CHECKS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        for statement in bad:
            c.execute(sa.text(statement))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and refusal in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_CHECKS


@pytest.fixture
def migrated(scratch):
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
    return scratch


def test_database_rejects_cross_tenant_reference(migrated):
    with conn(migrated) as c:
        with pytest.raises(sa.exc.IntegrityError, match="fk_stock_balances_item_id"):
            c.execute(sa.text("INSERT INTO stock_balances(tenant_id,item_id,warehouse_id,qty,value) VALUES (1,20,10,1,1)"))


def test_append_only_tables_cannot_be_changed_even_by_the_owner(migrated):
    with conn(migrated) as c:
        c.execute(sa.text("INSERT INTO stock_ledger(tenant_id,item_id,warehouse_id,qty_delta,value_delta,ref_type,ref_id,user_id,created_at,entry_date) VALUES (1,10,10,1,1,'OPENING',1,1,now(),CURRENT_DATE)"))
        c.execute(sa.text("INSERT INTO audit_log(tenant_id,user_id,entity,entity_id,action,detail,created_at) VALUES (1,1,'e',1,'a','{}',now())"))
        c.commit()
    # goods_receipt_lines (0.2.6) references stock_ledger, so a plain TRUNCATE is refused by that foreign key first;
    # with CASCADE it would pass the key, and the append-only trigger refuses it
    for stmt in ("UPDATE stock_ledger SET qty_delta=99", "DELETE FROM stock_ledger",
                 "TRUNCATE stock_ledger CASCADE", "UPDATE audit_log SET action='x'", "DELETE FROM audit_log"):
        with conn(migrated) as c:
            with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                c.execute(sa.text(stmt))
    with conn(migrated) as c, pytest.raises(sa.exc.DBAPIError, match="referenced in a foreign key constraint"):
        c.execute(sa.text("TRUNCATE stock_ledger"))
    with conn(migrated) as c:
        assert c.execute(sa.text("SELECT count(*) FROM stock_ledger")).scalar() == 1


def test_unbalanced_journal_cannot_be_committed(migrated):
    with conn(migrated) as c:
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date) VALUES (1,1,'OPENING',1,'',now(),CURRENT_DATE)"))
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,1,10,100,0),(1,1,11,0,60)"))
        with pytest.raises(sa.exc.DBAPIError, match="unbalanced"):
            c.commit()
    with conn(migrated) as c:  # balanced entry commits fine
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date) VALUES (2,1,'OPENING',2,'',now(),CURRENT_DATE)"))
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES (1,2,10,100,0),(1,2,11,0,100)"))
        c.commit()
        assert c.execute(sa.text("SELECT count(*) FROM journal_lines")).scalar() == 2


def test_hot_query_columns_are_indexed(migrated):
    with conn(migrated) as c:
        have = {r[0] for r in c.execute(sa.text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))}
    for name in ("ix_po_lines_po", "ix_so_lines_so", "ix_journal_lines_entry", "ix_journal_lines_account",
                 "ix_po_tenant_status", "ix_audit_entity", "ix_ledger_ref", "ix_ledger_item", "ix_journal_entries_date"):
        assert name in have


def apply_roles(url):
    """Runs db/roles.sql as the owner. The URL goes in -d: psql on Windows stops reading options at the first
    non-option argument, so `psql URL -v ... -f roles.sql` ignored the rest, read stdin and exited 0 having done
    nothing. -X keeps a psqlrc (e.g. AUTOCOMMIT off) out of it; no stdin, so a bad call fails instead of hanging."""
    r = subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", "-v", "app_password=app-pass-123", "-q",
                        "-f", os.path.join(ROOT, "db", "roles.sql"), "-d", plain(url)],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr


@ERP_APP_ROLE
def test_runtime_role_is_least_privilege(migrated):
    apply_roles(migrated)
    app_url = make_url(migrated).set(username="erp_app", password="app-pass-123")
    with conn(app_url) as c:
        assert c.execute(sa.text("SELECT count(*) FROM items")).scalar() == 2
        c.execute(sa.text("UPDATE items SET name='renamed' WHERE id=10"))            # allowed
        for stmt, msg in (("DELETE FROM items WHERE id=10", "permission denied"),
                          ("DELETE FROM finance_settings", "permission denied"),
                          ("UPDATE stock_ledger SET qty_delta=0", "permission denied"),
                          ("TRUNCATE items CASCADE", "permission denied"),
                          ("DROP TABLE items", "must be owner")):
            c.rollback()
            with pytest.raises(sa.exc.DBAPIError, match=msg):
                c.execute(sa.text(stmt))



@ERP_APP_ROLE
def test_runtime_role_adds_reservations_but_never_changes_or_deletes_them(migrated):
    """Roadmap 1.1: stock_reservations is append-only like stock_ledger: erp_app inserts, never updates or deletes."""
    apply_roles(migrated)
    with conn(migrated) as c:
        c.execute(sa.text("INSERT INTO stock_balances(tenant_id,item_id,warehouse_id,qty,value) VALUES (1,10,10,5,50)"))
        c.commit()
    app_url = make_url(migrated).set(username="erp_app", password="app-pass-123")
    with conn(app_url) as c:
        c.execute(sa.text("INSERT INTO stock_reservations(tenant_id,item_id,warehouse_id,qty_delta,kind,ref_type,ref_id,"
                          "line_id,user_id,created_at) VALUES (1,10,10,2,'RESERVE','SO',1,1,1,now())"))
        c.execute(sa.text("UPDATE stock_balances SET reserved = 2"))
        c.commit()
        for stmt in ("UPDATE stock_reservations SET qty_delta = 1", "DELETE FROM stock_reservations",
                     "TRUNCATE stock_reservations"):
            c.rollback()
            with pytest.raises(sa.exc.DBAPIError, match="permission denied"):
                c.execute(sa.text(stmt))

def start_api(url, mode="production") -> subprocess.CompletedProcess:
    """Starts the app (lifespan included) in mode (production or dev) against url and calls /health."""
    code = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
            "with TestClient(app) as c:\n    print('health', c.get('/health').status_code)")
    env = {k: v for k, v in os.environ.items() if k != "TEST_DATABASE_URL"}
    env.update(DATABASE_URL=url.render_as_string(hide_password=False), ENV=mode, SECRET_KEY="s" * 40,
               EMAIL_BACKEND="disabled", RATE_LIMIT_BACKEND="memory")  # production refuses to start without these
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)


def revisions() -> tuple[str, str]:
    """This code's Alembic head and the revision before it."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    script = ScriptDirectory.from_config(Config(os.path.join(ROOT, "alembic.ini")))
    head = script.get_current_head()
    return head, script.get_revision(head).down_revision


UPGRADE = "run `alembic upgrade head` as the database owner first"


def test_dev_api_refuses_a_database_not_at_the_alembic_head_and_never_builds_the_schema_itself(scratch):
    """R15 (a): on PostgreSQL the schema comes from Alembic only. In dev the API used to run create_all, which made the
    tables without their triggers or alembic_version, and a later `alembic upgrade head` then failed on them."""
    head, before = revisions()
    r = start_api(scratch, "dev")                                             # an empty database
    assert r.returncode != 0 and "health" not in r.stdout, r.stdout
    assert f"Refusing to start: the database has no Alembic revision; {UPGRADE}" in r.stderr, r.stderr[-800:]
    with conn(scratch) as c:                                                 # nothing was built behind Alembic's back
        assert c.execute(sa.text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")).scalar() == 0
    assert alembic(scratch, "upgrade", before).returncode == 0               # one migration behind
    r = start_api(scratch, "dev")
    assert r.returncode != 0, r.stdout
    assert f"the database is at Alembic revision {before}, this code needs {head}; {UPGRADE}" in r.stderr, r.stderr[-800:]
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    r = start_api(scratch, "dev")
    assert r.returncode == 0 and "health 200" in r.stdout, r.stdout + r.stderr[-800:]
    with conn(scratch) as c:                                                 # migrated by newer code than this
        c.execute(sa.text("UPDATE alembic_version SET version_num = 'f00dfeedbeef'"))
        c.commit()
    r = start_api(scratch, "dev")
    assert r.returncode != 0, r.stdout
    assert ("the database is at Alembic revision f00dfeedbeef, which this code does not know (migrated by newer code?); "
            "run the code that matches the database") in r.stderr, r.stderr[-800:]


@ERP_APP_ROLE
def test_production_api_as_erp_app_refuses_a_database_not_at_the_alembic_head(migrated):
    """R15 (a), production too: compose migrates before the API starts, so this only stops an API started against a
    database nobody migrated. erp_app may read alembic_version for it, never change it."""
    apply_roles(migrated)
    app_url = make_url(migrated).set(username="erp_app", password="app-pass-123")
    head, before = revisions()
    with conn(app_url) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == head
        with pytest.raises(sa.exc.DBAPIError, match="permission denied"):
            c.execute(sa.text("UPDATE alembic_version SET version_num = version_num"))
    with conn(migrated) as c:
        c.execute(sa.text("UPDATE alembic_version SET version_num = :v"), {"v": before})
        c.commit()
    r = start_api(app_url)
    assert r.returncode != 0 and "health" not in r.stdout, r.stdout
    assert f"the database is at Alembic revision {before}, this code needs {head}; {UPGRADE}" in r.stderr, r.stderr[-800:]
    with conn(migrated) as c:
        c.execute(sa.text("UPDATE alembic_version SET version_num = :v"), {"v": head})
        c.commit()
    r = start_api(app_url)
    assert r.returncode == 0 and "health 200" in r.stdout, r.stdout + r.stderr[-800:]


@ERP_APP_ROLE
def test_production_api_refuses_to_start_as_owner_or_superuser_and_starts_as_erp_app(migrated):
    """R3: the append-only triggers and the erp_app limits mean nothing if the API connects as the owner."""
    apply_roles(migrated)
    app_url = make_url(migrated).set(username="erp_app", password="app-pass-123")
    r = start_api(migrated)                                   # the test user: owner of every table (and superuser here)
    assert r.returncode != 0 and "Refusing to start" in r.stderr, r.stdout + r.stderr[-800:]
    r = start_api(app_url)
    assert r.returncode == 0 and "health 200" in r.stdout, r.stdout + r.stderr[-800:]
    with conn(migrated) as c:                                 # erp_app now owns one table: refused too
        c.execute(sa.text("ALTER TABLE doc_counters OWNER TO erp_app"))
        c.commit()
    r = start_api(app_url)
    assert r.returncode != 0 and "owns tables" in r.stderr, r.stdout + r.stderr[-800:]


# ---------------------------------------------------------------- backup / restore
def windows_bash():
    """A bash that runs natively on Windows (Git Bash / MSYS2 / Cygwin), or None. The WSL launcher does not count:
    it runs the script inside Linux, which cannot see these Windows paths or the Windows PostgreSQL client tools."""
    bash = shutil.which("bash")
    if not bash:
        return None
    v = subprocess.run([bash, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return bash if v.returncode == 0 and ("msys" in v.stdout or "cygwin" in v.stdout) else None


BASH = windows_bash() if os.name == "nt" else None
needs_shell = pytest.mark.skipif(os.name == "nt" and BASH is None,
                                 reason="Windows cannot execute scripts/*.sh directly and no Git Bash/MSYS2 bash is on PATH")


def run_script(name, env, *args):
    script, env = os.path.join(ROOT, "scripts", name), {**os.environ, **env}
    if os.name == "nt":  # WinError 193: run through bash, with its own GNU find/sha256sum ahead of System32\find.exe
        cmd, env["PATH"] = [BASH, script, *args], os.path.dirname(BASH) + os.pathsep + env.get("PATH", "")
    else:
        cmd = [script, *args]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=env)


@needs_shell
def test_backup_restore_verifies_good_data_and_catches_corruption(client, world, tmp_path):
    w = world
    stock_up(client, w)
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "5"}).json()
    client.post(f"/production-orders/{mo['id']}/release", headers=w["h"])
    client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"])
    # back up the test's own database (the one the API wrote to), not TEST_DATABASE_URL
    env = {"PG_URL": plain(APP_DB_URL), "BACKUP_DIR": str(tmp_path), "PG_ADMIN_URL": plain(make_url(URL).set(database="postgres").render_as_string(hide_password=False))}

    b = run_script("backup.sh", env)
    assert b.returncode == 0, b.stderr
    dump = b.stdout.strip().splitlines()[-1]
    r = run_script("restore_test.sh", env, dump)
    assert r.returncode == 0 and "RESTORE VERIFIED" in r.stdout, r.stdout + r.stderr

    with sa.create_engine(APP_DB_URL).begin() as c:               # silent corruption: balance drifts from ledger
        c.execute(sa.text("UPDATE stock_balances SET qty = qty + 1 WHERE id = (SELECT min(id) FROM stock_balances)"))
    bad = run_script("backup.sh", env).stdout.strip().splitlines()[-1]
    r = run_script("restore_test.sh", env, bad)
    assert r.returncode != 0 and "FAIL  stock balances equal the stock ledger" in r.stdout

    with open(dump, "ab") as f:                                   # tampered file is caught by the checksum
        f.write(b"x")
    r = run_script("restore_test.sh", env, dump)
    assert r.returncode != 0 and "checksum mismatch" in r.stdout


FAKE_TOOL = """#!/bin/sh
if [ "$1" = --version ]; then echo "{tool} (PostgreSQL) {major}.2 (Ubuntu {major}.2-1.pgdg26.04+1)"; exit 0; fi
echo "fake {tool} ran" >&2; exit 3
"""


def fake_client_tools(tmp_path, major) -> dict:
    """PATH with pg_dump and pg_restore first that report PostgreSQL `major` (as the PGDG builds print it) and fail
    loudly if asked to do anything else; psql stays the real one."""
    bin_dir = tmp_path / f"pg{major}"
    bin_dir.mkdir()
    for tool in ("pg_dump", "pg_restore"):
        (bin_dir / tool).write_text(FAKE_TOOL.format(tool=tool, major=major), newline="\n")
        (bin_dir / tool).chmod(0o755)
    return {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}


@needs_shell
def test_backup_and_restore_refuse_client_tools_newer_than_the_server(pg_admin, tmp_path):
    """R20: on CI the runner's pg_restore was newer than the PostgreSQL 16 service and failed on SET
    transaction_timeout. Both scripts stop before doing anything; the server's own major version passes."""
    server = int(pg_admin.execute(sa.text("SHOW server_version_num")).scalar()) // 10000
    admin_url = plain(make_url(URL).set(database="postgres").render_as_string(hide_password=False))
    backups, dump = tmp_path / "backups", tmp_path / "erp_x.dump"
    dump.write_bytes(b"never read")

    newer = fake_client_tools(tmp_path, server + 1)
    b = run_script("backup.sh", {**newer, "PG_URL": plain(URL), "BACKUP_DIR": str(backups)})
    assert b.returncode != 0 and f"pg_dump {server + 1} is newer than the PostgreSQL {server} server" in b.stderr, b.stdout + b.stderr
    assert "fake pg_dump ran" not in b.stderr and not list(backups.glob("*")), b.stderr   # no dump written
    r = run_script("restore_test.sh", {**newer, "PG_ADMIN_URL": admin_url}, str(dump))
    assert r.returncode != 0 and f"pg_restore {server + 1} is newer than the PostgreSQL {server} server" in r.stderr, r.stdout + r.stderr
    assert "fake pg_restore ran" not in r.stderr, r.stderr                                 # nothing restored

    same = fake_client_tools(tmp_path, server)                   # passes the check, so the (fake) tool runs
    b = run_script("backup.sh", {**same, "PG_URL": plain(URL), "BACKUP_DIR": str(backups)})
    assert "fake pg_dump ran" in b.stderr and "newer than" not in b.stderr, b.stdout + b.stderr
    r = run_script("restore_test.sh", {**same, "PG_ADMIN_URL": admin_url}, str(dump))
    assert "fake pg_restore ran" in r.stderr and "newer than" not in r.stderr, r.stdout + r.stderr


@needs_shell
def test_backup_retention_deletes_only_old_files(tmp_path):
    old = tmp_path / "erp_20200101T000000Z.dump"
    old.write_text("x"); (tmp_path / (old.name + ".sha256")).write_text("x")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    r = run_script("backup.sh", {"PG_URL": plain(URL), "BACKUP_DIR": str(tmp_path), "RETENTION_DAYS": "14"})
    assert r.returncode == 0, r.stderr
    assert not old.exists() and len(list(tmp_path.glob("erp_*.dump"))) == 1


def post(url, data=None, headers=None):
    """(status, Set-Cookie of erp_refresh or None) of a POST, 4xx included."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status, cookies = r.status, r.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        status, cookies = e.code, e.headers.get_all("Set-Cookie") or []
    jar = SimpleCookie()
    for c in cookies:
        jar.load(c)
    return status, jar.get("erp_refresh")


def check_sessions_in_production(base, email, password, backup_code):
    """0.2.2 in a production process as erp_app: the refresh cookie is Secure, and the role may rotate and end
    sessions (INSERT and UPDATE on login_sessions and refresh_tokens). 0.2.3: the admin signs in with a backup code
    (UPDATE on mfa_backup_codes, INSERT on audit_log)."""
    form = urllib.parse.urlencode({"username": email, "password": password}).encode()
    req = urllib.request.Request(base + "/auth/login", form, {"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=10) as r:
        answer = json.loads(r.read())
    assert answer["mfa"] == "code"
    body = json.dumps({"mfa_token": answer["mfa_token"], "code": backup_code}).encode()
    status, cookie = post(base + "/auth/login/code", body, {"Content-Type": "application/json"})
    assert status == 200 and cookie["secure"] and cookie["httponly"] and cookie["path"] == "/auth"
    assert cookie["samesite"].lower() == "strict"
    xhr = {"X-Requested-With": "XMLHttpRequest"}
    status, renewed = post(base + "/auth/refresh", headers={**xhr, "Cookie": f"erp_refresh={cookie.value}"})
    assert status == 200 and renewed["secure"] and renewed.value != cookie.value
    status, cleared = post(base + "/auth/logout", headers={**xhr, "Cookie": f"erp_refresh={renewed.value}"})
    assert status == 204 and cleared["max-age"] == "0" and cleared["secure"]
    assert post(base + "/auth/refresh", headers={**xhr, "Cookie": f"erp_refresh={renewed.value}"})[0] == 401


@ERP_APP_ROLE
def test_full_flow_on_migrated_db_as_least_privilege_role(scratch, tmp_path):
    """R21: the real app under uvicorn, on a DB built ONLY from migrations (triggers + composite FKs), as the
    restricted role, driven over HTTP by scripts/smoke_e2e.py as a deployment is. The script runs with -I -S (no
    site-packages), so it must need nothing but the standard library: it runs in the production image."""
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    apply_roles(scratch)
    app_url = make_url(scratch).set(username="erp_app", password="app-pass-123").render_as_string(hide_password=False)
    env = {k: v for k, v in os.environ.items() if k != "TEST_DATABASE_URL"}
    env.update(DATABASE_URL=app_url, ENV="production", ALLOW_SIGNUP="false", SECRET_KEY="s" * 40,
               EMAIL_BACKEND="disabled", RATE_LIMIT_BACKEND="memory")  # one process; compose runs it with Redis
    email, password = "smoke@example.com", "smoke-password-123"
    totp_secret = base64.b32encode(os.urandom(20)).decode()   # as the README's command makes SMOKE_TOTP_SECRET
    pasted = totp_secret + "\r\n"                              # as it arrives when pasted through Notepad
    r = subprocess.run([sys.executable, "-m", "app.bootstrap", "Smoke Co", email, password, "27AAPFU0939F1ZV"], cwd=ROOT,
                       env={**env, "BOOTSTRAP_TOTP_SECRET": pasted}, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    backup_codes = re.findall(r"\b[0-9a-z]{4}(?:-[0-9a-z]{4}){3}\b", r.stdout)
    script = [sys.executable, "-I", "-S", os.path.join(ROOT, "scripts", "smoke_e2e.py")]
    with running_api(env, tmp_path / "api.log") as base:
        smoke_env = {**env, "API_URL": base, "SMOKE_EMAIL": email, "SMOKE_PASSWORD": password,
                     "SMOKE_TOTP_SECRET": " ".join(totp_secret[i:i + 4] for i in range(0, 32, 4)).lower() + "\r\n"}
        # A second run in the same company passes too; it usually starts within the same 30 seconds as the first,
        # whose code it may not use again, so it waits for the next code.
        for _ in range(2):
            r = subprocess.run(script, cwd=ROOT, env=smoke_env, capture_output=True, text=True, timeout=300)
            assert r.returncode == 0 and "SMOKE OK" in r.stdout, (
                r.stdout[-500:] + r.stderr[-1500:] + "\nAPI log:\n" + (tmp_path / "api.log").read_text()[-2000:])
        r = subprocess.run(script, cwd=ROOT, env={**smoke_env, "SMOKE_PASSWORD": "not-the-password"},
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 1 and "SMOKE FAILED: POST /auth/login -> 401" in r.stderr, r.stdout + r.stderr
        r = subprocess.run(script, cwd=ROOT, env={k: v for k, v in smoke_env.items() if k != "SMOKE_TOTP_SECRET"},
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 1 and ("SMOKE FAILED: the login asks for a two-factor code: set SMOKE_TOTP_SECRET"
                                      in r.stderr), r.stdout + r.stderr
        check_sessions_in_production(base, email, password, backup_codes[0])
    r = subprocess.run(script, cwd=ROOT, env=smoke_env, capture_output=True, text=True, timeout=300)  # API stopped
    assert r.returncode == 1 and f"SMOKE FAILED: cannot reach {base}" in r.stderr, r.stdout + r.stderr


BEFORE_CREDIT_NOTES = "e4d21d247064"    # the revision before credit notes and refunds (roadmap 1.7, part 2)


def test_credit_notes_migration_gives_every_company_4100_and_goes_back_only_without_credit_notes(scratch):
    """Roadmap 1.7: an account 4100 of another type stops the upgrade, listed, with nothing changed; then every company
    gets 4100 Sales Returns, invoices, orders and receipts have credited and refunded nothing; the downgrade refuses
    while a credit note's or refund's posting exists and goes back once there is none."""
    at_receipts(scratch, [(800, "2026-12-06", "50.00", None, 1)])
    assert alembic(scratch, "upgrade", BEFORE_CREDIT_NOTES).returncode == 0
    with conn(scratch) as c:
        c.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) VALUES (1, '4100', 'Grants', 'asset')"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode != 0 and "company 1 has an account 4100 of type asset" in r.stderr \
        and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_CREDIT_NOTES
        assert c.execute(sa.text("SELECT to_regclass('credit_notes')")).scalar() is None
        c.execute(sa.text("DELETE FROM accounts WHERE code = '4100'"))
        c.commit()
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT count(*) FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a "
                                 "WHERE a.tenant_id = t.id AND a.code = '4100' AND a.type = 'income')")).scalar() == 0
        for table, column in (("invoice_balances", "credited"), ("sales_orders", "credited"),
                              ("customer_receipts", "refunded")):
            assert set(c.execute(sa.text(f"SELECT {column} FROM {table}")).scalars()) <= {Decimal("0")}, table
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (901,1,'REFUND',1,'Refund RF-26-27-000001',now(),'2026-12-10',1)"))
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_CREDIT_NOTES)
    assert r.returncode != 0 and "1 rows of company 1" in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('credit_notes')")).scalar() is not None
        c.execute(sa.text("ALTER TABLE journal_entries DISABLE TRIGGER USER"))     # by hand: a scratch database
        c.execute(sa.text("DELETE FROM journal_entries WHERE id = 901"))
        c.execute(sa.text("ALTER TABLE journal_entries ENABLE TRIGGER USER"))
        c.commit()
    assert alembic(scratch, "downgrade", BEFORE_CREDIT_NOTES).returncode == 0
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('customer_refunds')")).scalar() is None
        assert "refunded" not in columns(c, "customer_receipts") and "credited" not in columns(c, "sales_orders")
        assert c.execute(sa.text("SELECT count(*) FROM accounts WHERE code = '4100'")).scalar() == 0


BEFORE_SUPPLIER_PAYMENTS = "199b0b9eb2a5"   # the last revision before supplier payment documents (roadmap 1.10)


def at_supplier_payments(scratch, payments):
    """PO 7 (seed_received_po: 60.00 received before bills on 2026-12-01, payable then), at BEFORE_SUPPLIER_PAYMENTS a
    posted bill on it of 40.00 (2026-12-02, due 2026-12-20) and supplier payments as the code before 1.10 posted them,
    SUPPLIER_PAYMENT entries (ref the PO) Dr 2000 / Cr 1000, reversed ones with their exact opposite; the PO's paid is
    what stands. payments: [(entry id, day, amount, reversed on (a day) or None)]."""
    assert alembic(scratch, "upgrade", BEFORE_BILLS).returncode == 0
    with conn(scratch) as c:
        seed_two_tenants(c)
        seed_received_po(c, paid=0)
    assert alembic(scratch, "upgrade", BEFORE_SUPPLIER_PAYMENTS).returncode == 0
    with conn(scratch) as c:
        acct = lambda code: f"(SELECT id FROM accounts WHERE tenant_id = 1 AND code = '{code}')"
        c.execute(sa.text("INSERT INTO accounts(id,tenant_id,code,name,type) VALUES (12,1,'1000','cash','asset')"))
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (20,1,'SUPPLIER_BILL',7,'Bill PO-1',now(),'2026-12-02',1)"))
        c.execute(sa.text(f"INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES "
                          f"(1,20,{acct('2200')},40,0),(1,20,11,0,40)"))
        c.execute(sa.text("INSERT INTO supplier_bills(id,tenant_id,number,po_id,vendor_id,vendor_ref,vendor_ref_key,bill_date,"
                          "due_date,status,value,net_total,tax_total,variance,entry_id,entry_date,created_by,created_at) "
                          "VALUES (1,1,'BILL-00001',7,5,'A','A','2026-12-02','2026-12-20','posted',40,40,0,0,20,"
                          "'2026-12-02',1,now())"))
        paid = Decimal("0")
        for entry, day, amount, reversed_on in payments:
            for e, d, rev, ap, cash in ((entry, day, None, amount, 0), (entry + 1, reversed_on, entry, 0, amount)):
                if d is None:
                    continue
                c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,"
                                  "user_id,reverses_id) VALUES (:e,1,'SUPPLIER_PAYMENT',7,'Payment PO-1',now(),:d,1,:r)"),
                          {"e": e, "d": d, "r": rev})
                c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES "
                                  "(1,:e,11,:ap,:cash),(1,:e,12,:cash,:ap)"), {"e": e, "ap": ap, "cash": cash})
            if reversed_on is None:
                paid += Decimal(amount)
        c.execute(sa.text("UPDATE purchase_orders SET billed = 100, paid = :p WHERE id = 7"), {"p": paid})
        c.commit()


def test_supplier_payments_become_payment_documents_applied_oldest_due_first(scratch):
    """Roadmap 1.10: each payment from before becomes a payment document of the PO's supplier, numbered in date order,
    dated and posted by its own entry (kept), method other, applied to the PO's documents oldest due first: the bill
    (due 20 December) before what the receipts from before bills left payable (due 31 December, the supplier's 30
    days); the reversed one is a reversed document whose allocation was undone on the reversal's date. Each document's
    balance holds what stands, the PO's paid is unchanged, and the counter continues."""
    at_supplier_payments(scratch, [(900, "2026-12-03", "50.00", None), (902, "2026-12-04", "30.00", "2026-12-05"),
                                   (904, "2026-12-06", "40.00", None)])
    r = alembic(scratch, "upgrade", HEAD)
    assert r.returncode == 0, r.stderr[-3000:]
    with conn(scratch) as c:
        q = lambda sql: c.execute(sa.text(sql)).all()
        assert q("SELECT number, vendor_id, payment_date::text, amount, unallocated, method, status, entry_id, created_by "
                 "FROM supplier_payments ORDER BY id") == [
            ("PV-26-27-000001", 5, "2026-12-03", Decimal("50.00"), 0, "other", "posted", 900, 1),
            ("PV-26-27-000002", 5, "2026-12-04", Decimal("30.00"), 0, "other", "reversed", 902, 1),
            ("PV-26-27-000003", 5, "2026-12-06", Decimal("40.00"), 0, "other", "posted", 904, 1)]
        assert q("SELECT kind, bill_id, po_id, doc_date::text, due_date::text, total, allocated, debited FROM bill_balances "
                 "ORDER BY id") == [("received_before_bills", None, 7, "2026-12-01", "2026-12-31", Decimal("60.00"),
                                     Decimal("50.00"), 0),
                                    ("bill", 1, 7, "2026-12-02", "2026-12-20", Decimal("40.00"), Decimal("40.00"), 0)]
        assert q("SELECT p.number, x.kind, a.kind, a.amount, a.allocation_date::text, a.reverses_id IS NOT NULL "
                 "FROM supplier_payment_allocations a JOIN supplier_payments p ON p.id = a.payment_id "
                 "JOIN bill_balances x ON x.id = a.balance_id ORDER BY a.id") == [
            ("PV-26-27-000001", "bill", "allocation", Decimal("40.00"), "2026-12-03", False),
            ("PV-26-27-000001", "received_before_bills", "allocation", Decimal("10.00"), "2026-12-03", False),
            ("PV-26-27-000002", "received_before_bills", "allocation", Decimal("30.00"), "2026-12-04", False),
            ("PV-26-27-000002", "received_before_bills", "payment_reversal", Decimal("-30.00"), "2026-12-05", True),
            ("PV-26-27-000003", "received_before_bills", "allocation", Decimal("40.00"), "2026-12-06", False)]
        assert q("SELECT billed, paid, debited FROM purchase_orders WHERE id = 7") == [(100, 90, 0)]
        assert c.execute(sa.text("SELECT last FROM doc_counters WHERE prefix = 'PV-26-27' AND tenant_id = 1")).scalar() == 3
        assert c.execute(sa.text("SELECT count(*) FROM journal_entries WHERE ref_type = 'SUPPLIER_PAYMENT'")).scalar() == 4
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            c.execute(sa.text("UPDATE supplier_payment_allocations SET amount = 1"))
        c.rollback()
        with pytest.raises(sa.exc.IntegrityError, match="ck_bill_balances_allocated"):
            c.execute(sa.text("UPDATE bill_balances SET allocated = 41 WHERE bill_id = 1"))
        c.rollback()
    assert alembic(scratch, "downgrade", BEFORE_SUPPLIER_PAYMENTS).returncode == 0     # none posted since: it goes back
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('supplier_payments')")).scalar() is None
        assert c.execute(sa.text("SELECT paid FROM purchase_orders WHERE id = 7")).scalar() == Decimal("90.00")


def test_supplier_payments_migration_refuses_what_it_cannot_place_and_changes_nothing(scratch):
    """A payment entry that is not Dr 2000 / Cr 1000 of one amount, and a PO whose paid differs from its payments: the
    upgrade lists both and changes nothing; once fixed it goes through. A VENDOR_PAYMENT posted since stops the
    downgrade."""
    at_supplier_payments(scratch, [(900, "2026-12-03", "50.00", None)])
    with conn(scratch) as c:
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (910,1,'SUPPLIER_PAYMENT',7,'odd',now(),'2026-12-07',1)"))
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES "
                          "(1,910,11,5,0),(1,910,10,0,5)"))                      # Cr 1200, not cash
        c.execute(sa.text("UPDATE purchase_orders SET paid = 45 WHERE id = 7"))
        c.commit()
    r = alembic(scratch, "upgrade", HEAD)
    for says in ("supplier payment entry 910 of company 1 (PO-1) is not Dr 2000 / Cr 1000 of one positive amount",
                 "PO-1 of company 1: paid 45.00 less 0.00 taken back by debit notes, its payments' allocations 50.00",
                 "Nothing was changed"):
        assert r.returncode != 0 and says in r.stderr, r.stderr[-3000:]
    with conn(scratch) as c:
        assert c.execute(sa.text("SELECT to_regclass('supplier_payments')")).scalar() is None
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == BEFORE_SUPPLIER_PAYMENTS
        for table in ("journal_lines", "journal_entries"):                         # by hand: a scratch database
            c.execute(sa.text(f"ALTER TABLE {table} DISABLE TRIGGER USER"))
        c.execute(sa.text("DELETE FROM journal_lines WHERE entry_id = 910"))
        c.execute(sa.text("DELETE FROM journal_entries WHERE id = 910"))
        for table in ("journal_lines", "journal_entries"):
            c.execute(sa.text(f"ALTER TABLE {table} ENABLE TRIGGER USER"))
        c.execute(sa.text("UPDATE purchase_orders SET paid = 50 WHERE id = 7"))
        c.commit()
    assert alembic(scratch, "upgrade", HEAD).returncode == 0
    with conn(scratch) as c:
        c.execute(sa.text("INSERT INTO journal_entries(id,tenant_id,ref_type,ref_id,memo,created_at,entry_date,user_id) "
                          "VALUES (920,1,'VENDOR_PAYMENT',1,'Supplier payment',now(),'2026-12-08',1)"))
        c.execute(sa.text("INSERT INTO journal_lines(tenant_id,entry_id,account_id,debit,credit) VALUES "
                          "(1,920,11,1,0),(1,920,12,0,1)"))
        c.commit()
    r = alembic(scratch, "downgrade", BEFORE_SUPPLIER_PAYMENTS)
    assert r.returncode != 0 and "1 of company 1" in r.stderr and "Nothing was changed" in r.stderr, r.stderr[-2000:]
