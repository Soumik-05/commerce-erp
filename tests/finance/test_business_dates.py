"""Roadmap 0.2.5: every journal entry and stock movement has a business date (entry_date), the company's own date when
it was posted (India by default), kept apart from created_at; the trial balance and the P&L can be run as of a date."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from tests.conftest import book, make_widgets, signup, stock_up

NOV_30_LATE = "2026-11-30T18:29:59+00:00"    # 23:59:59 on 30 November in India
DEC_1_EARLY = "2026-11-30T18:30:00+00:00"    # 00:00:00 on 1 December in India, still 30 November in UTC


def D(x):
    return Decimal(str(x))


def dated():
    """{(ref_type, entry_date)} of every journal entry, and of every stock movement."""
    from app.core.db import SessionLocal
    from app.modules.finance.models import JournalEntry
    from app.modules.inventory.models import StockLedger
    with SessionLocal() as db:
        return ({(e.ref_type, e.entry_date) for e in db.scalars(select(JournalEntry))},
                {(r.ref_type, r.entry_date) for r in db.scalars(select(StockLedger))})


def sell(client, w, qty="4", price="500"):
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["widget"], "qty": qty, "unit_price": price}]}).json()
    for step in ("confirm", "ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    return so


def test_every_posting_is_dated_with_the_company_date_in_india(client, world, books_at):
    w = world
    books_at(NOV_30_LATE)
    po = stock_up(client, w)
    books_at(DEC_1_EARLY)
    assert make_widgets(client, w, "10")[1].status_code == 200
    so = sell(client, w)
    assert client.post(f"/sales-orders/{so['id']}/payments", headers=w["h"], json={"amount": "2360"}).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "100"}).status_code == 200
    other = signup(client, "Beta Foods", "admin@beta.com")
    workbook = book(Items=[["sku", "name", "kind", "uom", "reorder_level", "sale_price"], ["RICE", "Rice", "raw", "kg", 0, 0]],
                    Warehouses=[["code", "name"], ["MAIN", "Main"]],
                    OpeningStock=[["sku", "warehouse_code", "qty", "unit_cost"], ["RICE", "MAIN", 10, 2]])
    r = client.post("/imports/commit", headers=other, files={"file": ("x.xlsx", workbook, "application/octet-stream")})
    assert r.status_code == 200 and r.json()["committed"], r.text
    nov30, dec1 = date(2026, 11, 30), date(2026, 12, 1)
    journals, stock = dated()
    assert journals == {("PO_RECEIPT", nov30), ("SO_SHIP", dec1), ("INVOICE", dec1), ("PAYMENT", dec1),
                        ("SUPPLIER_PAYMENT", dec1), ("OPENING", dec1)}
    assert stock == {("PO_RECEIPT", nov30), ("MO_CONSUME", dec1), ("MO_OUTPUT", dec1), ("SO_SHIP", dec1),
                     ("OPENING", dec1)}


def test_a_new_company_keeps_its_books_in_india_time(client):
    from app.core.db import SessionLocal
    from app.modules.finance.models import FinanceSettings
    signup(client)
    signup(client, "Beta Foods", "admin@beta.com")
    with SessionLocal() as db:
        assert [s.timezone for s in db.scalars(select(FinanceSettings).order_by(FinanceSettings.tenant_id))] == \
            ["Asia/Kolkata", "Asia/Kolkata"]


@pytest.fixture
def history(client, world, books_at):
    """Bought on 10 November, made and sold on 20 November, paid on 2 December (all at noon in India)."""
    w = world
    books_at("2026-11-10T06:30:00+00:00")
    stock_up(client, w)                                       # inventory 1400 / AP 1400
    books_at("2026-11-20T06:30:00+00:00")
    assert make_widgets(client, w, "10")[1].status_code == 200   # 10 widgets at 24 each, inside inventory
    so = sell(client, w)                                      # 4 widgets: COGS 96, sales 2000, GST 360
    books_at("2026-12-02T06:30:00+00:00")
    assert client.post(f"/sales-orders/{so['id']}/payments", headers=w["h"], json={"amount": "2360"}).status_code == 200
    return w


def balances(client, h, as_of=None):
    r = client.get("/reports/trial-balance", headers=h, params={"as_of": as_of} if as_of else None)
    assert r.status_code == 200, r.text
    tb = r.json()
    assert D(tb["total_debit"]) == D(tb["total_credit"])      # balanced on every date
    return {a["code"]: D(a["balance"]) for a in tb["accounts"] if D(a["balance"])}


def test_the_trial_balance_and_the_pnl_can_be_run_as_of_a_date(client, history):
    h = history["h"]
    assert balances(client, h, "2026-11-09") == {}
    assert balances(client, h, "2026-11-10") == {"1200": D(1400), "2000": D(-1400)}
    nov = {"1100": D(2360), "1200": D(1304), "2000": D(-1400), "2100": D(-360), "4000": D(-2000), "5000": D(96)}
    assert balances(client, h, "2026-11-30") == balances(client, h, "2026-12-01") == nov
    paid = {**{k: v for k, v in nov.items() if k != "1100"}, "1000": D(2360)}
    assert balances(client, h, "2026-12-02") == balances(client, h) == paid      # no date: everything
    pnl = lambda **p: {k: D(v) for k, v in client.get("/reports/profit-and-loss", headers=h, params=p).json().items()}
    assert pnl(as_of="2026-11-19") == {"income": 0, "expense": 0, "net_profit": 0}
    assert pnl(as_of="2026-11-20") == pnl() == {"income": D(2000), "expense": D(96), "net_profit": D(1904)}


def test_gl_inventory_equals_the_stock_value_as_of_every_date(client, history):
    from app.core.db import SessionLocal
    from app.modules.inventory.models import StockLedger
    for day in ("2026-11-09", "2026-11-10", "2026-11-19", "2026-11-20", "2026-12-02"):
        with SessionLocal() as db:
            stock = db.scalar(select(func.coalesce(func.sum(StockLedger.value_delta), 0))
                              .where(StockLedger.entry_date <= date.fromisoformat(day)))
        assert balances(client, history["h"], day).get("1200", D(0)) == D(stock), day


@pytest.mark.parametrize("as_of", ["2026-13-01", "2026-02-30", "soon"])
def test_as_of_must_be_a_date(client, as_of):
    h = signup(client)
    for path in ("/reports/trial-balance", "/reports/profit-and-loss"):
        assert client.get(path, headers=h, params={"as_of": as_of}).status_code == 422
