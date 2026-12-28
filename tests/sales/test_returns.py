"""Sales returns (roadmap 1.7): goods back from an invoiced shipment, numbered SR-26-27-000001 per company and financial
year, into a warehouse of the company (the shipment's by default, a non-sellable quarantine too) at the cost they left
with (Dr 1200 / Cr 5000, the return that completes a shipment line taking the rest of its value), never more than the
shipment line less its earlier returns, reversed whole only while its stock is unused."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import (ON_PG, assert_returns_match_postings, assert_shipments_match_postings, posting_dates, signup,
                            user)

REASON = "damaged in transit"


@pytest.fixture
def shop(client, books_at):
    """A Maharashtra company on 2026-12-16 with chips (5 %) at a cost of 10 each, 50 in stock, and nuts (18 %) of which
    3 cost 10.00 together (one at 5, two at 2.50), a customer, a quarantine warehouse whose stock is not for sale, and an
    accountant."""
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "CHIPS": mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5"}),
         "NUTS": mk("/items", {"sku": "NUTS", "name": "Cashew nuts", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "q": mk("/warehouses", {"code": "QUAR", "name": "Returns quarantine", "sellable": False}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"}),
         "cust": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27"})}
    for sku, qty, price in (("CHIPS", "50", "10"), ("NUTS", "1", "5"), ("NUTS", "2", "2.50")):
        po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
            {"item_id": w[sku], "qty": qty, "unit_price": price}]}).json()
        assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
        assert client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": w["wh"], "lines": [
            {"line_id": po["lines"][0]["id"], "qty": qty}]}).status_code == 200
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    return w


def shipped(client, w, lines: dict, invoice=True, h=None) -> tuple[dict, dict]:
    """An order of these quantities ({sku: qty}) at 100 each, confirmed, shipped whole as one shipment and (invoice)
    invoiced: the order and its shipment."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"], "lines": [
        {"item_id": w[s], "qty": q, "unit_price": "100"} for s, q in lines.items()]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{so['id']}/shipments", headers=w["h"], json={
        "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in so["lines"]]})
    assert r.status_code == 201, r.text
    if invoice:
        assert client.post(f"/sales-orders/{so['id']}/shipments/{r.json()['id']}/invoice", headers=w["h"]).status_code == 201
    return so, r.json()


def back(client, w, so, shipment, qtys: dict, h=None, **extra):
    """POSTs a return of these quantities ({sku: qty}) of the shipment; the answer."""
    line = {l["item_id"]: l["id"] for l in shipment["lines"]}
    return client.post(f"/sales-orders/{so['id']}/shipments/{shipment['id']}/returns", headers=h or w["h"], json={
        "lines": [{"line_id": line[w[s]], "qty": q} for s, q in qtys.items()], "reason": REASON, **extra})


def stock(client, w) -> dict:
    return {r["sku"]: (D(r["qty"]), D(r["value"])) for r in client.get("/reports/stock", headers=w["h"]).json()}


def books(client, w) -> dict:
    rows = {r["code"]: D(r["balance"]) for r in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]}
    assert sum(rows.values(), D("0")) == 0
    return rows


def consistent(client, w):
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    assert books(client, w).get("1200", D("0")) == sum((v for _, v in stock(client, w).values()), D("0"))
    assert_returns_match_postings()
    assert_shipments_match_postings()


def test_a_return_brings_goods_back_at_the_cost_they_left_with(client, shop):
    """3 chips shipped at 10 each and invoiced; 1 comes back: SR-26-27-000001 into the shipment's warehouse, 10.00 of
    stock again, Dr 1200 / Cr 5000 10.00, the order line's returned_qty 1 and the shipment line's too. The order's
    status and amounts do not change (its credit note will)."""
    w = shop
    before = stock(client, w)["CHIPS"]
    so, s = shipped(client, w, {"CHIPS": "3"})
    order = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    r = back(client, w, so, s, {"CHIPS": "1"})
    assert r.status_code == 201, r.text
    ret = r.json()
    me = client.get("/me", headers=w["h"]).json()["id"]
    assert (ret["number"], ret["so_id"], ret["so_number"], ret["shipment_id"], ret["warehouse_id"], ret["posting_date"],
            ret["value"], ret["status"], ret["reason"], ret["created_by"]) == \
           ("SR-26-27-000001", so["id"], so["number"], s["id"], w["wh"], "2026-12-16", "10.00", "posted", REASON, me)
    assert [(l["shipment_line_id"], l["so_line_id"], l["item_id"], l["qty"], l["value"]) for l in ret["lines"]] == \
           [(s["lines"][0]["id"], so["lines"][0]["id"], w["CHIPS"], "1.0000", "10.00")]
    assert ret["order"]["lines"][0]["returned_qty"] == "1.0000"
    assert {k: ret["order"][k] for k in ("status", "total", "due", "paid")} == \
           {k: order[k] for k in ("status", "total", "due", "paid")}
    assert stock(client, w)["CHIPS"] == (before[0] - 2, before[1] - 20)
    entries = client.get("/reports/journals", headers=w["h"], params={"ref_type": "SO_RETURN"}).json()
    [e] = entries
    assert (e["ref_id"], e["posting_date"]) == (so["id"], "2026-12-16") and "SR-26-27-000001" in e["memo"]
    assert sorted((l["account"], l["debit"], l["credit"]) for l in e["lines"]) == \
           [("1200", "10.00", "0.00"), ("5000", "0.00", "10.00")]
    [sh] = client.get(f"/sales-orders/{so['id']}/shipments", headers=w["h"]).json()
    assert sh["lines"][0]["returned_qty"] == "1.0000"
    assert [x["number"] for x in client.get(f"/sales-orders/{so['id']}/returns", headers=w["h"]).json()] == [ret["number"]]
    got = client.get(f"/sales-returns/{ret['id']}", headers=w["h"]).json()
    assert (got["number"], got["so_number"], got["shipment_number"]) == (ret["number"], so["number"], s["number"])
    consistent(client, w)


def test_three_returns_of_a_line_bring_back_exactly_what_left_and_stock_ends_as_before(client, shop):
    """The nuts: 3 that cost 10.00 together, shipped whole. Returned one at a time: 3.33, 3.33, then the rest 3.34; the
    stock and its value are then exactly what they were before the shipment (acceptance)."""
    w = shop
    before = stock(client, w)["NUTS"]
    assert before == (3, D("10.00"))
    so, s = shipped(client, w, {"NUTS": "3"})
    assert s["value"] == "10.00" and stock(client, w)["NUTS"] == (0, 0)
    values = []
    for _ in range(3):
        r = back(client, w, so, s, {"NUTS": "1"})
        assert r.status_code == 201, r.text
        values.append(r.json()["value"])
    assert values == ["3.33", "3.33", "3.34"]
    assert stock(client, w)["NUTS"] == before
    assert [x["number"][-1] for x in client.get(f"/sales-orders/{so['id']}/returns", headers=w["h"]).json()] == ["1", "2", "3"]
    consistent(client, w)


def test_never_more_is_returned_than_was_shipped_less_earlier_returns(client, shop):
    w = shop
    so, s = shipped(client, w, {"CHIPS": "3", "NUTS": "2"})
    assert back(client, w, so, s, {"CHIPS": "2"}).status_code == 201
    before = stock(client, w)
    r = back(client, w, so, s, {"NUTS": "1", "CHIPS": "2"})
    assert r.status_code == 409 and r.json()["error"] == "Return exceeds what was shipped"
    assert r.json()["detail"] == {"line_id": s["lines"][0]["id"], "shipped": "3.0000", "returned": "2.0000",
                                  "returnable": "1.0000"}
    assert stock(client, w) == before                           # nothing moved: the nuts line was refused with it
    line = s["lines"][0]["id"]
    for lines, code in (([{"line_id": 999999, "qty": "1"}], 422), ([{"line_id": line, "qty": "1"}] * 2, 422),
                        ([{"line_id": line, "qty": "0"}], 422), ([], 422)):
        r = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=w["h"],
                        json={"lines": lines, "reason": REASON})
        assert r.status_code == code, r.text
    assert client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=w["h"],
                       json={"lines": [{"line_id": line, "qty": "1"}]}).status_code == 422      # a reason is needed
    assert back(client, w, so, s, {"CHIPS": "1"}).status_code == 201                          # the last one fits
    assert back(client, w, so, s, {"CHIPS": "0.0001"}).status_code == 409
    consistent(client, w)


def test_only_an_invoiced_posted_shipment_of_the_order_is_returned(client, shop):
    w = shop
    so, s = shipped(client, w, {"CHIPS": "2"}, invoice=False)
    r = back(client, w, so, s, {"CHIPS": "1"})
    assert r.status_code == 409 and r.json()["error"] == "Only an invoiced shipment is returned: reverse a shipment not invoiced yet"
    assert client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/reverse", headers=w["acct"],
                       json={"reason": "wrong goods"}).status_code == 200
    r = back(client, w, so, s, {"CHIPS": "1"})
    assert r.status_code == 409 and r.json()["error"] == "This shipment is reversed"
    other, s2 = shipped(client, w, {"CHIPS": "1"})
    assert back(client, w, so, s2, {"CHIPS": "1"}).status_code == 404       # another order's shipment
    assert back(client, w, other, s2, {"CHIPS": "1"}).status_code == 201
    consistent(client, w)


def test_returned_goods_may_go_into_a_quarantine_whose_stock_is_not_for_sale(client, shop):
    """Two chips back into QUAR (not sellable): its stock holds them at their cost, MAIN does not get them; an order from
    QUAR is refused (409), so they are never sold."""
    w = shop
    so, s = shipped(client, w, {"CHIPS": "5"})
    r = back(client, w, so, s, {"CHIPS": "2"}, warehouse_id=w["q"])
    assert r.status_code == 201 and (r.json()["warehouse_id"], r.json()["value"]) == (w["q"], "20.00"), r.text
    assert stock(client, w)["CHIPS"] == (47, D("470.00"))
    from app.core.db import engine
    with engine.connect() as c:
        at = dict(c.execute(sa.text("SELECT warehouse_id, qty FROM stock_balances WHERE item_id = :i"), {"i": w["CHIPS"]}).all())
    assert (at[w["wh"]], at[w["q"]]) == (45, 2)
    r = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["q"], "lines": [
        {"item_id": w["CHIPS"], "qty": "1", "unit_price": "100"}]})
    assert r.status_code == 409 and r.json() == {"error": "This warehouse's stock is not for sale",
                                                 "detail": {"warehouse_id": w["q"]}}
    consistent(client, w)


def test_a_return_is_dated_on_or_after_the_orders_postings_and_never_in_a_closed_month(client, shop):
    w = shop
    so, s = shipped(client, w, {"CHIPS": "2"})
    assert back(client, w, so, s, {"CHIPS": "1"}, posting_date="2026-12-15").status_code == 409    # before its invoice
    assert back(client, w, so, s, {"CHIPS": "1"}, posting_date="2026-12-17").status_code == 422    # the future
    r = back(client, w, so, s, {"CHIPS": "1"}, posting_date="2026-12-16")
    assert r.status_code == 201 and r.json()["posting_date"] == "2026-12-16"
    journals, moves = posting_dates()
    assert ("SO_RETURN", date(2026, 12, 16)) in journals & moves


def test_a_return_is_reversed_while_its_stock_is_unused(client, shop):
    """The accountant reverses a return keyed in error: its stock goes back out at the value it came in with, its entry
    is reversed, the quantities count as returned no more, and the line can be returned again. Once only; not by sales
    (no posting.reverse)."""
    w = shop
    so, s = shipped(client, w, {"CHIPS": "3"})
    ret = back(client, w, so, s, {"CHIPS": "2"}).json()
    sales = user(client, w, "sales@acme.com", "sales")
    path = f"/sales-orders/{so['id']}/returns/{ret['id']}/reverse"
    assert client.post(path, headers=sales, json={"reason": "keyed twice"}).status_code == 403
    before = stock(client, w)["CHIPS"]
    r = client.post(path, headers=w["acct"], json={"reason": "keyed twice"})
    assert r.status_code == 200 and r.json()["lines"][0]["returned_qty"] == "0.0000", r.text
    assert stock(client, w)["CHIPS"] == (before[0] - 2, before[1] - 20)
    got = client.get(f"/sales-returns/{ret['id']}", headers=w["h"]).json()
    assert got["status"] == "reversed"
    r = client.post(path, headers=w["acct"], json={"reason": "keyed twice"})
    assert r.status_code == 409 and r.json()["error"] == "Already reversed"
    assert back(client, w, so, s, {"CHIPS": "3"}).status_code == 201               # all three may come back now
    audit = client.get("/reports/audit", headers=w["h"], params={"limit": 50}).json()
    assert {a["action"] for a in audit if a["entity"] == "sales_order"} >= {"return", "reverse_return"}
    assert [x["status"] for x in client.get("/sales-returns", headers=w["h"]).json()] == ["posted", "reversed"]
    assert [x["status"] for x in client.get("/sales-returns", headers=w["h"], params={"status": "reversed"}).json()] == ["reversed"]
    consistent(client, w)


def test_a_return_whose_stock_was_sold_again_is_not_reversed(client, shop):
    """The nuts come back (all 3) and one is sold again: reversing the return would take stock that may have been used,
    so 409 and nothing moves."""
    w = shop
    so, s = shipped(client, w, {"NUTS": "3"})
    ret = back(client, w, so, s, {"NUTS": "3"}).json()
    shipped(client, w, {"NUTS": "1"}, invoice=False)
    before = stock(client, w)
    r = client.post(f"/sales-orders/{so['id']}/returns/{ret['id']}/reverse", headers=w["acct"], json={"reason": "wrong"})
    assert r.status_code == 409 and r.json()["error"] == "Stock from this posting may already have been used"
    assert stock(client, w) == before
    consistent(client, w)


def test_a_return_is_idempotent_and_bound_to_its_lines(client, shop):
    w = shop
    so, s = shipped(client, w, {"CHIPS": "3"})
    key = {**w["h"], "Idempotency-Key": "return-1"}
    first, again = back(client, w, so, s, {"CHIPS": "1"}, h=key), back(client, w, so, s, {"CHIPS": "1"}, h=key)
    assert first.status_code == again.status_code == 201 and first.json()["id"] == again.json()["id"]
    assert back(client, w, so, s, {"CHIPS": "2"}, h=key).status_code == 422           # the key names another body
    assert len(client.get(f"/sales-orders/{so['id']}/returns", headers=w["h"]).json()) == 1


def test_returns_are_of_their_own_company_and_only_sales_posts_them(client, shop):
    w = shop
    so, s = shipped(client, w, {"CHIPS": "3"})
    ret = back(client, w, so, s, {"CHIPS": "1"}).json()
    other = signup(client, "Other Co", "boss@other.com")
    other_wh = client.post("/warehouses", headers=other, json={"code": "OTH", "name": "Other"}).json()["id"]
    assert back(client, w, so, s, {"CHIPS": "1"}, h=other).status_code == 404
    assert back(client, w, so, s, {"CHIPS": "1"}, warehouse_id=other_wh).status_code == 404
    for path in (f"/sales-orders/{so['id']}/returns", f"/sales-returns/{ret['id']}"):
        assert client.get(path, headers=other).status_code == 404
    assert client.get("/sales-returns", headers=other).json() == []
    assert client.post(f"/sales-orders/{so['id']}/returns/{ret['id']}/reverse", headers=other,
                       json={"reason": "not mine"}).status_code == 404
    assert back(client, w, so, s, {"CHIPS": "1"}, h=w["acct"]).status_code == 403    # no sales.write
    assert client.get("/sales-returns", headers=w["acct"]).status_code == 200         # sales.read


def test_the_database_refuses_a_return_line_over_its_shipment_and_a_changed_return(client, shop):
    if not ON_PG:
        pytest.skip("triggers are PostgreSQL's")
    w = shop
    so, s = shipped(client, w, {"CHIPS": "2"})
    ret = back(client, w, so, s, {"CHIPS": "2"}).json()
    from app.core.db import engine
    for sql in ("UPDATE sales_returns SET value = 0 WHERE id = :r",
                "UPDATE sales_returns SET reason = 'changed' WHERE id = :r",
                "UPDATE sales_return_lines SET qty = 1 WHERE return_id = :r",
                "INSERT INTO sales_return_lines (tenant_id, return_id, shipment_line_id, so_line_id, item_id, qty, value, "
                "ledger_id) SELECT tenant_id, return_id, shipment_line_id, so_line_id, item_id, 1, 0, ledger_id "
                "FROM sales_return_lines WHERE return_id = :r"):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text(sql), {"r": ret["id"]})
            c.commit()


@pytest.mark.skipif(not (os.getenv("TEST_DATABASE_URL") or "").startswith("postgresql"), reason="needs PostgreSQL")
def test_returns_of_one_line_at_once_never_take_back_more_than_shipped(client, shop):
    """Returns lock the order first, so each sees the others: of four returns of 2 of a line of 5 at once, two fit."""
    w = shop
    so, s = shipped(client, w, {"CHIPS": "5"})
    with ThreadPoolExecutor(4) as ex:
        answers = [f.result() for f in [ex.submit(back, client, w, so, s, {"CHIPS": "2"}) for _ in range(4)]]
    assert sorted(r.status_code for r in answers) == [201, 201, 409, 409]
    assert {r.json()["error"] for r in answers if r.status_code == 409} == {"Return exceeds what was shipped"}
    consistent(client, w)
