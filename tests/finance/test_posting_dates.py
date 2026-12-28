"""Roadmap 0.2.5: a posting can be dated (posting_date, default the company's today), never after the company's today,
and postings stay in date order per document and per item and warehouse, so every "as of" view is a real point in
history: the books balance, GL inventory equals the stock value, and no stock or open balance is negative."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import bill_received, one_of_each, posting_counts, posting_dates

NOON_13_DEC = "2026-12-13T06:30:00+00:00"     # 12:00 in India


def D(x):
    return Decimal(str(x))


def nov(day):
    return date(2026, 11, day)


@pytest.fixture
def w(world, books_at):
    books_at(NOON_13_DEC)
    return world


def call(client, w, path, body=None, day=None, key=None):
    body = {**(body or {}), "posting_date": day} if day else body
    return client.post(path, headers={**w["h"], **({"Idempotency-Key": key} if key else {})}, json=body)


def ok(r):
    assert r.status_code in (200, 201), r.text
    return r.json()


def refused(r, status, error):
    assert (r.status_code, r.json()["error"]) == (status, error), r.text
    return r.json()["detail"]


def buy(client, w, day, wh=None, steel="100", bolt="400", steel_price="10"):
    po = ok(client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": steel, "unit_price": steel_price},
        {"item_id": w["bolt"], "qty": bolt, "unit_price": "1"}]}))
    ok(client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]))
    ok(call(client, w, f"/purchase-orders/{po['id']}/receive", {"warehouse_id": wh or w["wh"], "lines": [
        {"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]}, day))
    return po["id"]


def released(client, w, qty="10"):
    mo = ok(client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"],
                                                                      "qty": qty}))
    ok(client.post(f"/production-orders/{mo['id']}/release", headers=w["h"]))
    return mo["id"]


def confirmed(client, w, qty="4"):
    so = ok(client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
            "lines": [{"item_id": w["widget"], "qty": qty, "unit_price": "500"}]}))
    ok(client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]))
    return so["id"]


def test_every_posting_can_be_dated_and_records_its_date(client, w):
    po = buy(client, w, "2026-11-10")
    ok(call(client, w, f"/production-orders/{released(client, w)}/complete", {}, "2026-11-12"))
    so = confirmed(client, w)
    ok(call(client, w, f"/sales-orders/{so}/ship", None, "2026-11-15"))
    ok(call(client, w, f"/sales-orders/{so}/invoice", None, "2026-11-16"))
    ok(call(client, w, f"/sales-orders/{so}/payments", {"amount": "2360"}, "2026-11-20"))
    [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()        # roadmap 1.7: one widget back
    ret = ok(call(client, w, f"/sales-orders/{so}/shipments/{s['id']}/returns", {
        "lines": [{"line_id": s["lines"][0]["id"], "qty": "1"}], "reason": "damaged in transit"}, "2026-11-21"))
    ok(call(client, w, f"/sales-orders/{so}/returns/{ret['id']}/credit-note", {}, "2026-11-22"))
    [receipt] = client.get("/receipts", headers=w["h"]).json()                      # 590.00 of it back as an advance
    ok(call(client, w, f"/receipts/{receipt['id']}/refunds", {"amount": "590", "method": "bank", "reason": "returned"},
            "2026-11-23"))
    bill_received(client, w, po, "2026-11-24")
    ok(call(client, w, f"/purchase-orders/{po}/payments", {"amount": "100"}, "2026-11-25"))
    journals, stock = posting_dates()
    assert journals == {("PO_RECEIPT", nov(10)), ("SO_SHIP", nov(15)), ("INVOICE", nov(16)), ("RECEIPT", nov(20)),
                        ("SO_RETURN", nov(21)), ("CREDIT_NOTE", nov(22)), ("REFUND", nov(23)),
                        ("SUPPLIER_BILL", nov(24)), ("SUPPLIER_PAYMENT", nov(25))}
    assert stock == {("PO_RECEIPT", nov(10)), ("MO_CONSUME", nov(12)), ("MO_OUTPUT", nov(12)), ("SO_SHIP", nov(15)),
                     ("SO_RETURN", nov(21))}
    audit = client.get("/reports/audit", headers=w["h"]).json()
    dated = {(a["entity"], a["action"]): a["detail"].get("posting_date") for a in audit}
    assert dated[("purchase_order", "receive")] == "2026-11-10" and dated[("production_order", "complete")] == "2026-11-12"
    assert [dated[("sales_order", s)] for s in ("ship", "invoice", "payment", "return", "credit_note")] == \
        ["2026-11-15", "2026-11-16", "2026-11-20", "2026-11-21", "2026-11-22"]
    assert dated[("customer_receipt", "refund")] == "2026-11-23"
    assert dated[("purchase_order", "bill")] == "2026-11-24" and dated[("purchase_order", "payment")] == "2026-11-25"


def test_a_posting_cannot_be_dated_after_the_company_today(client, world, books_at):
    books_at("2026-12-13T19:00:00+00:00")             # 00:30 on 14 December in India, still 13 December in UTC
    todo = one_of_each(client, world, "2026-12-14")    # the company's today: allowed
    before = posting_counts()
    for kind, (path, body) in todo.items():
        detail = refused(call(client, world, path, body, "2026-12-15"), 422, "Posting date cannot be in the future")
        assert detail == {"today": "2026-12-14"}, kind
    assert posting_counts() == before                  # nothing written
    for kind, (path, body) in todo.items():
        ok(call(client, world, path, body, "2026-12-14"))


def test_without_a_date_a_posting_is_dated_the_company_today(client, w):
    todo = one_of_each(client, w, "2026-11-10")
    for kind, (path, body) in todo.items():
        ok(client.post(path, headers=w["h"], json=body or None))
    journals, stock = posting_dates()
    assert {d for _, d in journals | stock} == {nov(10), date(2026, 12, 13)}


@pytest.mark.parametrize("bad", ["2026-11-31", "13/12/2026", "yesterday"])
def test_a_posting_date_must_be_a_date(client, w, bad):
    todo = one_of_each(client, w, "2026-11-10")
    before = posting_counts()
    for kind, (path, body) in todo.items():
        assert call(client, w, path, body, bad).status_code == 422, kind
    assert posting_counts() == before


def test_a_document_posts_in_date_order(client, w):
    po = buy(client, w, "2026-11-10")
    later = "This document already has a later posting"
    lines = client.get(f"/purchase-orders/{po}", headers=w["h"]).json()["lines"]
    bill = {"vendor_ref": "INV-1", "bill_date": "2026-11-09", "lines": [
        {"line_id": l["id"], "qty": l["qty"], "unit_price": l["unit_price"]} for l in lines]}
    refused(call(client, w, f"/purchase-orders/{po}/bills", bill, "2026-11-09"), 409, later)   # before its receipt
    ok(call(client, w, f"/purchase-orders/{po}/bills", bill, "2026-11-10"))
    assert refused(call(client, w, f"/purchase-orders/{po}/payments", {"amount": "100"}, "2026-11-09"), 409, later) == \
        {"last_posting_date": "2026-11-10"}
    ok(call(client, w, f"/purchase-orders/{po}/payments", {"amount": "100"}, "2026-11-10"))      # the same day: fine
    ok(call(client, w, f"/production-orders/{released(client, w)}/complete", {}, "2026-11-10"))
    so = confirmed(client, w)
    ok(call(client, w, f"/sales-orders/{so}/ship", None, "2026-11-15"))
    assert refused(call(client, w, f"/sales-orders/{so}/invoice", None, "2026-11-14"), 409, later) == \
        {"last_posting_date": "2026-11-15"}
    ok(call(client, w, f"/sales-orders/{so}/invoice", None, "2026-11-15"))
    ok(call(client, w, f"/sales-orders/{so}/payments", {"amount": "1000"}, "2026-11-20"))
    refused(call(client, w, f"/sales-orders/{so}/payments", {"amount": "1000"}, "2026-11-19"), 409, later)
    so_now = client.get(f"/sales-orders/{so}", headers=w["h"]).json()
    assert (so_now["status"], D(so_now["paid"])) == ("invoiced", D(1000))        # the refused payment left nothing
    # a partial receipt is a posting of its PO too
    part = ok(client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["bolt"], "qty": "10", "unit_price": "1"}]}))
    ok(client.post(f"/purchase-orders/{part['id']}/approve", headers=w["h"]))
    half = {"warehouse_id": w["wh"], "lines": [{"line_id": part["lines"][0]["id"], "qty": "5"}]}
    ok(call(client, w, f"/purchase-orders/{part['id']}/receive", half, "2026-11-21"))
    refused(call(client, w, f"/purchase-orders/{part['id']}/receive", half, "2026-11-20"), 409, later)


def test_stock_moves_in_date_order_per_item_and_warehouse(client, w):
    spare = ok(client.post("/warehouses", headers=w["h"], json={"code": "SPARE", "name": "Spare"}))["id"]
    buy(client, w, "2026-11-10")
    mo = released(client, w)
    before = posting_counts()
    detail = refused(call(client, w, f"/production-orders/{mo}/complete", {}, "2026-11-09"), 409,
                     "This item already moved at this warehouse on a later date")
    assert detail["warehouse_id"] == w["wh"] and detail["item_id"] in (w["steel"], w["bolt"])
    assert detail["last_movement_date"] == "2026-11-10"
    assert posting_counts() == before
    assert client.get(f"/production-orders/{mo}", headers=w["h"]).json()["status"] == "released"
    buy(client, w, "2026-11-05", wh=spare)               # another warehouse keeps its own order
    ok(call(client, w, f"/production-orders/{mo}/complete", {}, "2026-11-10"))    # the same day: fine


def test_the_idempotency_key_covers_the_date(client, w):
    todo = one_of_each(client, w, "2026-11-10")
    path, body = todo["shipment"]
    first = ok(call(client, w, path, body, "2026-11-20", key="ship-1"))
    refused(call(client, w, path, body, "2026-11-21", key="ship-1"), 422,
            "Idempotency-Key was already used for a different request")
    assert ok(call(client, w, path, body, "2026-11-20", key="ship-1")) == first
    path, _ = todo["invoice"]                            # no body and an empty one are the same request
    first = ok(client.post(path, headers={**w["h"], "Idempotency-Key": "inv-1"}))
    assert ok(client.post(path, headers={**w["h"], "Idempotency-Key": "inv-1"}, json={})) == first


def test_every_as_of_view_is_a_real_point_in_history(client, w):
    """A month of dated postings, out of order across documents; on every day the trial balance balances, GL
    inventory equals the stock value, no stock is negative, and receivables and payables are never below zero."""
    from app.core.db import SessionLocal
    from app.modules.inventory.models import StockLedger
    a = buy(client, w, "2026-11-03")
    ok(call(client, w, f"/production-orders/{released(client, w)}/complete", {}, "2026-11-05"))
    s1 = confirmed(client, w)
    ok(call(client, w, f"/sales-orders/{s1}/ship", None, "2026-11-08"))
    b = buy(client, w, "2026-11-25", steel="50", bolt="100", steel_price="12")
    bill_received(client, w, a, "2026-11-11")
    ok(call(client, w, f"/purchase-orders/{a}/payments", {"amount": "700"}, "2026-11-12"))
    ok(call(client, w, f"/sales-orders/{s1}/invoice", None, "2026-11-09"))
    ok(call(client, w, f"/production-orders/{released(client, w, '5')}/complete", {}, "2026-11-28"))
    ok(call(client, w, f"/sales-orders/{s1}/payments", {"amount": "1180"}, "2026-11-20"))
    s2 = confirmed(client, w, "6")
    ok(call(client, w, f"/sales-orders/{s2}/ship", None, "2026-12-05"))
    ok(call(client, w, f"/purchase-orders/{a}/payments", {"amount": "700"}, "2026-12-01"))
    bill_received(client, w, b, "2026-12-02")
    ok(call(client, w, f"/purchase-orders/{b}/payments", {"amount": "700"}, "2026-12-03"))
    ok(call(client, w, f"/sales-orders/{s1}/payments", {"amount": "1180"}, "2026-12-02"))
    ok(call(client, w, f"/sales-orders/{s2}/invoice", None, "2026-12-06"))
    day = date(2026, 10, 31)
    while day <= date(2026, 12, 13):
        tb = client.get("/reports/trial-balance", headers=w["h"], params={"as_of": day.isoformat()}).json()
        assert D(tb["total_debit"]) == D(tb["total_credit"]), day
        bal = {r["code"]: D(r["balance"]) for r in tb["accounts"]}
        with SessionLocal() as db:
            upto = StockLedger.entry_date <= day
            stock = db.scalar(sa.select(sa.func.coalesce(sa.func.sum(StockLedger.value_delta), 0)).where(upto))
            negative = db.execute(sa.select(StockLedger.item_id).where(upto)
                                  .group_by(StockLedger.item_id, StockLedger.warehouse_id)
                                  .having(sa.func.sum(StockLedger.qty_delta) < 0)).all()
        assert bal["1200"] == D(stock) and not negative, day
        assert bal["1100"] >= 0 and bal["2000"] <= 0 and bal["2200"] <= 0, day   # receivable, payable and GRNI
        day += timedelta(days=1)
