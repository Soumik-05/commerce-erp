"""R24: every business date is the company's (India unless changed), whatever the machine's clock or time zone. At 19:00
UTC on 13 December it is already 00:30 on the 14th in India, and at 18:29 UTC it is still 23:59 on the 13th: postings,
supplier bill and due dates, the date-order rule and period close all take India's date. The books' clock is frozen
with books_at; the suite also runs with TZ=UTC, as CI does."""
from datetime import date
from decimal import Decimal

import pytest

from tests.conftest import posting_dates, stock_up

AFTER_MIDNIGHT = "2026-12-13T19:00:00+00:00"     # 00:30 on 14 December in India, still the 13th in UTC
BEFORE_MIDNIGHT = "2026-12-13T18:29:00+00:00"    # 23:59 on 13 December in India


def refused(r, status, error):
    assert (r.status_code, r.json()["error"]) == (status, error), r.text
    return r.json()["detail"]


def ordered(client, w, qty="10"):
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": qty, "unit_price": "10"}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    return po


def receive(client, w, po, day=None):
    return client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]],
        **({"posting_date": day} if day else {})})


@pytest.mark.parametrize("instant, today, tomorrow, due", [
    (AFTER_MIDNIGHT, "2026-12-14", "2026-12-15", "2027-01-13"),
    (BEFORE_MIDNIGHT, "2026-12-13", "2026-12-14", "2027-01-12"),
])
def test_postings_and_supplier_bills_take_the_date_in_india(client, world, books_at, instant, today, tomorrow, due):
    w = world
    books_at(instant)
    assert client.get("/periods", headers=w["h"]).json()["today"] == today
    po = stock_up(client, w)                                     # received with no date given
    receipts = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    assert [r["posting_date"] for r in receipts] == [today]
    lines = [{"line_id": l["id"], "qty": l["qty"], "unit_price": l["unit_price"]} for l in po["lines"]]
    bill = lambda day, ref: client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"],
                                        json={"vendor_ref": ref, "bill_date": day, "lines": lines})
    assert refused(bill(tomorrow, "INV-1"), 422, "The bill date cannot be in the future") == {"today": today}
    r = bill(today, "INV-1")
    assert (r.status_code, r.json()["status"], r.json()["posting_date"], r.json()["due_date"]) == \
        (201, "posted", today, due)                              # due: the supplier's 30 days from the bill date
    pay = lambda **day: client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "100", **day})
    assert refused(pay(posting_date=tomorrow), 422, "Posting date cannot be in the future") == {"today": today}
    assert pay().status_code == 200
    day = date.fromisoformat(today)
    assert posting_dates() == ({("PO_RECEIPT", day), ("SUPPLIER_BILL", day), ("VENDOR_PAYMENT", day)},  # a payment
                               {("PO_RECEIPT", day)})                                             # document (1.10)


def test_the_date_order_rule_compares_dates_in_india(client, world, books_at):
    """The CI failure (R24): stock received at 00:30 in India is dated the 14th, so a movement dated the machine's UTC
    date (the 13th) comes before it and is refused; one dated the company's today is not."""
    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.core.errors import DomainError
    from app.modules.finance import service as finance
    from app.modules.identity import service as identity
    from app.modules.inventory import service as inventory
    from app.modules.inventory.models import StockLedger
    w = world
    books_at(AFTER_MIDNIGHT)
    stock_up(client, w)
    with SessionLocal() as db:
        admin = identity.user_by_email(db, "admin@acme.com")
        ctx = Ctx(admin.id, admin.tenant_id, admin.role)
        assert finance.today(db, ctx.tenant_id) == date(2026, 12, 14)
        inventory.lock_balances(db, ctx.tenant_id, issues=[(w["bolt"], w["wh"])])
        with pytest.raises(DomainError, match="already moved at this warehouse on a later date"):
            inventory.issue(db, ctx, w["bolt"], w["wh"], Decimal("1"), "SO_SHIP", 1, entry_date=date(2026, 12, 13))
        db.rollback()
        inventory.lock_balances(db, ctx.tenant_id, issues=[(w["bolt"], w["wh"])])
        moved = inventory.issue(db, ctx, w["bolt"], w["wh"], Decimal("1"), "SO_SHIP", 1, entry_date=finance.today(db, ctx.tenant_id))
        row = db.get(StockLedger, moved.ledger_id)
        assert (row.entry_date, moved.value) == (date(2026, 12, 14), Decimal("1.00"))
        db.rollback()
    late = ordered(client, w)                                    # another PO, so only the stock's order applies
    assert refused(receive(client, w, late, "2026-12-13"), 409, "This item already moved at this warehouse on a later date") \
        == {"item_id": w["steel"], "warehouse_id": w["wh"], "last_movement_date": "2026-12-14"}
    assert receive(client, w, late).status_code == 200


def test_a_month_ends_at_midnight_in_india(client, world, books_at):
    w = world
    books_at("2026-12-31T18:29:00+00:00")                       # 23:59 on 31 December in India
    stock_up(client, w)
    assert refused(client.post("/periods/2026-12/close", headers=w["h"]), 409, "That month has not ended yet") == \
        {"today": "2026-12-31"}
    books_at("2026-12-31T18:30:00+00:00")                       # midnight in India, still 31 December in UTC
    assert client.get("/periods", headers=w["h"]).json()["today"] == "2027-01-01"
    r = client.post("/periods/2026-12/close", headers=w["h"])
    assert r.status_code == 200, r.text
    late = ordered(client, w)
    assert refused(receive(client, w, late, "2026-12-31"), 409, "This date is in a closed period") == \
        {"closed_through": "2026-12-31"}
    assert receive(client, w, late).json()["status"] == "received"
    receipts = client.get(f"/purchase-orders/{late['id']}/receipts", headers=w["h"]).json()
    assert [r["posting_date"] for r in receipts] == ["2027-01-01"]
