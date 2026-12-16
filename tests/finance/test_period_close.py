"""Roadmap 0.2.5: an admin closes the books through a month that has ended (every earlier month with it) after
pre-close checks as of its last day, and reopens a month (every later one with it) with a reason; both audited. No
posting may be dated in a closed period, for any document type, and the database refuses such rows too."""
import threading
import time
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, book, one_of_each, posting_counts, signup, user

NOON_13_DEC = "2026-12-13T06:30:00+00:00"     # 12:00 on 13 December in India: November has ended, December not
CHECKS = ["trial_balance_balances", "gl_inventory_equals_stock_valuation", "stock_ledger_reconciles_to_balances"]


@pytest.fixture
def nov(client, world, books_at):
    """A company whose November has one document waiting for each kind of posting (earlier postings on 5 Nov)."""
    books_at(NOON_13_DEC)
    return world, one_of_each(client, world, "2026-11-05")


def call(client, h, path, body=None, day=None):
    return client.post(path, headers=h, json={**(body or {}), "posting_date": day} if day else body)


def refused(r, status, error):
    assert (r.status_code, r.json()["error"]) == (status, error), r.text
    return r.json()["detail"]


def close(client, h, month):
    return client.post(f"/periods/{month}/close", headers=h)


def reopen(client, h, month, reason="Late supplier bill for November"):
    return client.post(f"/periods/{month}/reopen", headers=h, json={"reason": reason})


def audited(client, h, action):
    entries = client.get("/reports/audit", headers=h, params={"limit": 500}).json()
    return [a for a in entries if a["entity"] == "period" and a["action"] == action]


def test_close_after_passing_checks_and_reopen_with_a_reason(client, nov):
    w, _ = nov
    h = w["h"]
    assert client.get("/periods", headers=h).json() == {"timezone": "Asia/Kolkata", "today": "2026-12-13",
                                                         "closed_through": None}
    check = client.get("/periods/close-check", headers=h, params={"through": "2026-11"})
    assert check.status_code == 200, check.text
    assert check.json()["ok"] and check.json()["as_of"] == "2026-11-30"
    assert [(c["check"], c["ok"]) for c in check.json()["checks"]] == [(name, True) for name in CHECKS]
    assert client.get("/periods", headers=h).json()["closed_through"] is None       # checking closes nothing

    r = close(client, h, "2026-11")
    assert r.status_code == 200, r.text
    assert r.json()["closed_through"] == "2026-11-30" and r.json()["checks"] == check.json()["checks"]
    assert client.get("/periods", headers=h).json()["closed_through"] == "2026-11-30"
    [entry] = audited(client, h, "close")
    assert entry["entity_id"] == 202611 and entry["detail"]["through"] == "2026-11"
    assert entry["detail"]["closed_through"] == {"from": None, "to": "2026-11-30"}
    assert entry["detail"]["checks"] == check.json()["checks"]                      # stored with the close
    for month in ("2026-11", "2026-10"):                                            # earlier months closed with it
        assert refused(close(client, h, month), 409, "That month is already closed") == {"closed_through": "2026-11-30"}

    assert reopen(client, h, "2026-11", reason="").status_code == 422               # a reason is required
    r = reopen(client, h, "2026-11")
    assert r.status_code == 200, r.text
    assert r.json() == {"reopened_from": "2026-11", "closed_through": "2026-10-31"}
    [entry] = audited(client, h, "reopen")
    assert entry["detail"] == {"from": "2026-11", "reason": "Late supplier bill for November",
                               "closed_through": {"from": "2026-11-30", "to": "2026-10-31"}}
    refused(reopen(client, h, "2026-11"), 409, "That month is not closed")
    for month in ("2026-12", "2027-01"):
        refused(close(client, h, month), 409, "That month has not ended yet")
        refused(client.get("/periods/close-check", headers=h, params={"through": month}), 409,
                "That month has not ended yet")


def test_reopening_a_month_reopens_every_later_one(client, nov, books_at):
    w, _ = nov
    books_at("2027-01-13T06:30:00+00:00")
    assert close(client, w["h"], "2026-12").status_code == 200                      # closes November too
    assert reopen(client, w["h"], "2026-11").json()["closed_through"] == "2026-10-31"
    assert close(client, w["h"], "2026-11").json()["closed_through"] == "2026-11-30"


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "nov", "2026-11-01"])
def test_a_period_is_a_month(client, nov, month):
    w, _ = nov
    assert close(client, w["h"], month).status_code in (404, 422)
    assert reopen(client, w["h"], month).status_code in (404, 422)
    assert client.get("/periods/close-check", headers=w["h"], params={"through": month}).status_code == 422


def test_posting_into_a_closed_period_is_refused_for_every_document_type(client, nov):
    w, todo = nov
    h = w["h"]
    assert close(client, h, "2026-11").status_code == 200
    before = posting_counts()
    for kind, (path, body) in todo.items():
        detail = refused(call(client, h, path, body, "2026-11-20"), 409, "This date is in a closed period")
        assert detail == {"closed_through": "2026-11-30"}, kind
        refused(call(client, h, path, body, "2026-11-30"), 409, "This date is in a closed period")
    assert posting_counts() == before                                               # nothing written
    statuses = {o["status"] for o in client.get("/sales-orders", headers=h).json()}
    assert statuses == {"confirmed", "shipped", "invoiced"}
    assert reopen(client, h, "2026-11").status_code == 200
    for kind, (path, body) in todo.items():                                         # open again: allowed
        r = call(client, h, path, body, "2026-11-20")
        assert r.status_code in (200, 201), (kind, r.text)                     # a bill is created: 201
    assert [len(audited(client, h, a)) for a in ("close", "reopen")] == [1, 1]


def test_the_opening_stock_import_is_refused_in_a_closed_period(client, books_at):
    """The import is dated the day it is loaded, so only a clock that went back puts it in a closed period."""
    books_at(NOON_13_DEC)
    h = signup(client)
    assert close(client, h, "2026-11").status_code == 200
    books_at("2026-11-30T06:30:00+00:00")
    workbook = book(Items=[["sku", "name", "kind", "uom", "reorder_level", "sale_price", "hsn_code", "gst_rate"],
                           ["RICE", "Rice", "raw", "kg", 0, 0, None, 5]],
                    Warehouses=[["code", "name"], ["MAIN", "Main"]],
                    OpeningStock=[["sku", "warehouse_code", "qty", "unit_cost"], ["RICE", "MAIN", 10, 2]])
    r = client.post("/imports/commit", headers=h, files={"file": ("x.xlsx", workbook, "application/octet-stream")})
    refused(r, 409, "This date is in a closed period")
    assert client.get("/items", headers=h).json() == [] and posting_counts() == (0, 0)     # nothing saved


def test_only_an_admin_closes_reopens_or_checks(client, nov):
    w, _ = nov
    for role in ("accountant", "approver"):
        h = user(client, w, f"{role}@acme.com", role)
        assert close(client, h, "2026-11").status_code == 403
        assert reopen(client, h, "2026-11").status_code == 403
        assert client.get("/periods/close-check", headers=h, params={"through": "2026-11"}).status_code == 403
    assert client.get("/periods", headers=user(client, w, "acc2@acme.com", "accountant")).status_code == 200
    assert client.get("/periods", headers=user(client, w, "wh@acme.com", "warehouse")).status_code == 403
    assert client.get("/periods", headers=w["h"]).json()["closed_through"] is None


def test_each_company_closes_its_own_books(client, nov):
    w, todo = nov
    other = signup(client, "Beta Foods", "admin@beta.com")
    assert close(client, other, "2026-11").status_code == 200
    assert client.get("/periods", headers=w["h"]).json()["closed_through"] is None
    path, body = todo["customer payment"]
    assert call(client, w["h"], path, body, "2026-11-20").status_code == 200


# ---- pre-close checks: each failure made by direct SQL as the owner, dated in November
def owner_sql(*statements, params=None):
    from app.core.db import engine
    with engine.begin() as c:
        for s in statements:
            c.execute(sa.text(s), params or {})


def account(code):
    from app.core.db import engine
    with engine.connect() as c:
        return c.execute(sa.text("SELECT id, tenant_id FROM accounts WHERE code = :c ORDER BY tenant_id LIMIT 1"),
                         {"c": code}).one()


def entry(day, *lines):
    """A journal entry dated day with lines [(account code, debit, credit)], written straight into the tables in one
    transaction (the balance trigger checks the entry at commit)."""
    from app.core.db import engine
    tenant, ids = account("1000")[1], {code: account(code)[0] for code, _, _ in lines}
    with engine.begin() as c:
        c.execute(sa.text("INSERT INTO journal_entries (id, tenant_id, ref_type, ref_id, memo, entry_date, created_at) "
                          "VALUES (9001, :t, 'OPENING', 1, 'by hand', :d, CURRENT_TIMESTAMP)"), {"t": tenant, "d": day})
        for code, debit, credit in lines:
            c.execute(sa.text("INSERT INTO journal_lines (tenant_id, entry_id, account_id, debit, credit) "
                              "VALUES (:t, 9001, :a, :dr, :cr)"), {"t": tenant, "a": ids[code], "dr": debit, "cr": credit})


def unbalance_the_books(day="2026-11-15"):
    """Only the owner can: the deferred balance trigger must be switched off (and back on) around the insert. The
    other deferred checks on journal lines (reversals, 0.2.6) run first, so the table has no pending trigger events
    when the trigger is switched back on; the entry is not a reversal, so they pass."""
    tenant = account("1000")[1]
    off, on = ("ALTER TABLE journal_lines DISABLE TRIGGER trg_journal_balanced",
               "SET CONSTRAINTS ALL IMMEDIATE; ALTER TABLE journal_lines ENABLE TRIGGER trg_journal_balanced"
               ) if ON_PG else ("SELECT 1", "SELECT 1")
    owner_sql(off,
              "INSERT INTO journal_entries (id, tenant_id, ref_type, ref_id, memo, entry_date, created_at) "
              "VALUES (9002, :t, 'OPENING', 2, 'by hand', :d, CURRENT_TIMESTAMP)",
              "INSERT INTO journal_lines (tenant_id, entry_id, account_id, debit, credit) VALUES (:t, 9002, :a, 5, 0)",
              on, params={"t": tenant, "d": day, "a": account("1000")[0]})


def inventory_off_the_books(day="2026-11-15"):
    entry(day, ("1200", 50, 0), ("2000", 0, 50))      # balanced, but no stock behind it


def balances_off_the_ledger():
    owner_sql("UPDATE stock_balances SET qty = qty + 1 WHERE id = (SELECT min(id) FROM stock_balances)")


FAILURES = {"trial_balance_balances": [unbalance_the_books],
            "gl_inventory_equals_stock_valuation": [inventory_off_the_books],
            "stock_ledger_reconciles_to_balances": [balances_off_the_ledger],
            "all three": [unbalance_the_books, inventory_off_the_books, balances_off_the_ledger]}


@pytest.mark.parametrize("failure", list(FAILURES))
def test_a_failing_check_refuses_the_close_and_lists_every_failure(client, nov, failure):
    w, _ = nov
    h = w["h"]
    for make in FAILURES[failure]:
        make()
    failed = CHECKS if failure == "all three" else [failure]
    check = client.get("/periods/close-check", headers=h, params={"through": "2026-11"}).json()
    assert not check["ok"] and [c["check"] for c in check["checks"] if not c["ok"]] == failed
    detail = refused(close(client, h, "2026-11"), 409, "Pre-close checks failed")
    assert detail["failed"] == failed and detail["as_of"] == "2026-11-30"
    assert [c["check"] for c in detail["checks"]] == CHECKS
    assert client.get("/periods", headers=h).json()["closed_through"] is None and not audited(client, h, "close")


def test_the_failure_details_say_what_is_off(client, nov):
    w, _ = nov
    unbalance_the_books()
    inventory_off_the_books()
    balances_off_the_ledger()
    checks = {c["check"]: c["detail"] for c in refused(close(client, w["h"], "2026-11"), 409, "Pre-close checks failed")["checks"]}
    tb = checks["trial_balance_balances"]
    assert Decimal(tb["total_debit"]) - Decimal(tb["total_credit"]) == Decimal("5.00")
    inv = checks["gl_inventory_equals_stock_valuation"]
    assert Decimal(inv["gl_inventory"]) - Decimal(inv["stock_valuation"]) == Decimal("50.00")
    rec = checks["stock_ledger_reconciles_to_balances"]
    assert rec["count"] == 1 and len(rec["mismatches"]) == 1


def test_the_checks_are_as_of_the_month_end(client, nov):
    """Something off in December does not stop November closing; the stock ledger is reconciled as a whole."""
    w, _ = nov
    unbalance_the_books("2026-12-01")
    inventory_off_the_books("2026-12-02")
    assert client.get("/periods/close-check", headers=w["h"], params={"through": "2026-11"}).json()["ok"]
    assert close(client, w["h"], "2026-11").status_code == 200


# ---- a close and the postings it races
pg_only = pytest.mark.skipif(not ON_PG, reason="row locks need PostgreSQL (TEST_DATABASE_URL)")


def waiting_on_a_lock(timeout=10):
    """Waits until another connection of the test's database waits for a lock."""
    from app.core.db import engine
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as c:
            if c.execute(sa.text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                 "AND wait_event_type = 'Lock'")).scalar():
                return True
        time.sleep(0.05)
    return False


def ctx_of(email="admin@acme.com"):
    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.modules.identity import service as identity
    with SessionLocal() as db:
        u = identity.user_by_email(db, email)
        return Ctx(u.id, u.tenant_id, u.role)


@pg_only
def test_a_close_waits_for_a_posting_in_progress_and_includes_it(client, nov):
    from datetime import date
    from app.core.db import SessionLocal
    from app.modules.finance import service as finance
    from app.modules.sales import service as sales
    w, todo = nov
    so_id = int(todo["customer payment"][0].split("/")[2])
    ctx, done = ctx_of(), {}
    with SessionLocal() as paying:
        sales.receive_payment(paying, ctx, so_id, Decimal("100"), date(2026, 11, 20))    # not committed yet

        def closing():
            with SessionLocal() as db:
                done["result"] = finance.close_period(db, ctx, "2026-11")
                db.commit()
        t = threading.Thread(target=closing)
        t.start()
        assert waiting_on_a_lock()
        assert t.is_alive()                                       # the close waits for the posting
        paying.commit()
    t.join(30)
    assert done["result"]["closed_through"].isoformat() == "2026-11-30"
    assert all(c["ok"] for c in done["result"]["checks"])          # the checks saw the payment
    assert client.get(f"/sales-orders/{so_id}", headers=w["h"]).json()["paid"] == "100.00"


@pg_only
def test_a_posting_waits_for_a_close_in_progress_and_is_then_refused(client, nov):
    from datetime import date
    from app.core.db import SessionLocal
    from app.core.errors import DomainError
    from app.modules.finance import service as finance
    from app.modules.sales import service as sales
    w, todo = nov
    so_id = int(todo["customer payment"][0].split("/")[2])
    ctx, done = ctx_of(), {}
    with SessionLocal() as closing:
        finance.close_period(closing, ctx, "2026-11")                                    # not committed yet

        def paying():
            with SessionLocal() as db:
                try:
                    sales.receive_payment(db, ctx, so_id, Decimal("100"), date(2026, 11, 20))
                    db.commit()
                    done["result"] = "paid"
                except DomainError as e:
                    done["result"] = e.message
        t = threading.Thread(target=paying)
        t.start()
        assert waiting_on_a_lock()
        assert t.is_alive()                                       # the posting waits for the close
        closing.commit()
    t.join(30)
    assert done["result"] == "This date is in a closed period"
    assert client.get(f"/sales-orders/{so_id}", headers=w["h"]).json()["paid"] == "0.00"
