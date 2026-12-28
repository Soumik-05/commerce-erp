"""Partial shipments (roadmap 1.3), across stock, reservations and the books. Two partial shipments equal one full
shipment in stock and GL; their cost of goods sold is the same whenever the average cost is a whole paisa or the last
shipment takes the last units, and otherwise differs by at most 0.01 per line per extra shipment (each issue is valued
to the paisa), while COGS + stock left always equals the value received. Reconcile holds and GL inventory (1200) equals
the stock valuation after every step. Reversing one shipment brings back and reserves again only its quantities."""
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import assert_shipments_match_postings, signup, user

REASON = {"reason": "posted by mistake"}


def company(client, email="admin@acme.com"):
    """A company with a customer, a vendor, warehouse MAIN and items A and B (raw, sold as they are)."""
    h = signup(client, "Acme " + email, email)
    mk = lambda path, body: client.post(path, json=body, headers=h).json()["id"]
    return {"h": h, "a": mk("/items", {"sku": "A", "name": "Item A", "kind": "raw", "gst_rate": "18"}),
            "b": mk("/items", {"sku": "B", "name": "Item B", "kind": "raw", "gst_rate": "18"}),
            "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
            "vendor": mk("/partners", {"kind": "vendor", "name": "V", "state_code": "27"}),
            "cust": mk("/partners", {"kind": "customer", "name": "C", "state_code": "27"})}


def receive(client, w, lines: dict[str, tuple[str, str]]):
    """Buys and receives {item: (qty, unit price)} at MAIN."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w[i], "qty": q, "unit_price": p} for i, (q, p) in lines.items()]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]})
    assert r.status_code == 200, r.text


def order(client, w, lines: dict[str, str]) -> dict:
    """A confirmed order of {item: qty} at 100 each; the order (with its line ids)."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w[i], "qty": q, "unit_price": "100"} for i, q in lines.items()]}).json()
    r = client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"])
    assert r.status_code == 200, r.text
    return r.json()


def ship(client, w, so, qtys: dict[str, str], h=None, **extra):
    """Ships {item: qty} of the order's lines; the answer."""
    line = {l["item_id"]: l["id"] for l in so["lines"]}
    return client.post(f"/sales-orders/{so['id']}/shipments", headers=h or w["h"], json={
        "lines": [{"line_id": line[w[i]], "qty": q} for i, q in qtys.items()], **extra})


def books(client, w) -> dict:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()
    rows = {r["code"]: Decimal(r["balance"]) for r in tb["accounts"]}
    assert sum(rows.values(), Decimal("0")) == 0                     # debits equal credits
    return rows


def stock(client, w) -> dict:
    """{sku: (on hand, reserved, value)}, after checking reconcile, GL inventory = stock value, and that every shipment
    posting belongs to its shipment."""
    rows = {r["sku"]: (Decimal(r["qty"]), Decimal(r["reserved"]), Decimal(r["value"]))
            for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    assert books(client, w).get("1200", Decimal("0")) == sum((v for _, _, v in rows.values()), Decimal("0"))
    assert_shipments_match_postings()
    return rows


def test_two_partial_shipments_equal_one_full_shipment_in_stock_value_and_gl(client):
    """Average cost a whole paisa (12.50): shipping 4 then 6 and shipping 10 at once move the same stock, value and
    books. Item B is shipped in two parts, item A whole, from identical receipts."""
    w = company(client)
    receive(client, w, {"a": ("15", "12.50"), "b": ("15", "12.50")})
    whole, parts = order(client, w, {"a": "10"}), order(client, w, {"b": "10"})
    r = ship(client, w, whole, {"a": "10"})
    assert r.status_code == 201, r.text
    after_whole = stock(client, w)
    r = ship(client, w, parts, {"b": "4"})
    assert r.status_code == 201 and r.json()["order"]["status"] == "partially_shipped", r.text
    mid = stock(client, w)
    assert mid["B"] == (Decimal("11"), Decimal("6"), Decimal("137.50"))
    r = ship(client, w, parts, {"b": "6"})
    assert r.status_code == 201 and r.json()["order"]["status"] == "shipped", r.text
    end = stock(client, w)
    assert end["A"] == end["B"] == after_whole["A"] == (Decimal("5"), Decimal("0"), Decimal("62.50"))
    cogs = lambda so: [Decimal(s["value"]) for s in client.get(f"/sales-orders/{so['id']}/shipments", headers=w["h"]).json()]
    assert cogs(whole) == [Decimal("125.00")] and cogs(parts) == [Decimal("50.00"), Decimal("75.00")]
    assert books(client, w)["5000"] == Decimal("250.00")


def test_the_last_shipment_takes_the_last_units_with_all_their_value(client):
    """A non-terminating average (10.01 for 3 units): when the last shipment takes the last units it takes the whole
    remaining value, so the parts add up to the whole exactly."""
    w = company(client)
    receive(client, w, {"a": ("1", "3.33"), "b": ("1", "3.33")})
    receive(client, w, {"a": ("2", "3.34"), "b": ("2", "3.34")})     # 3 units worth 10.01 each
    whole, parts = order(client, w, {"a": "3"}), order(client, w, {"b": "3"})
    assert ship(client, w, whole, {"a": "3"}).status_code == 201
    for q in ("1", "1", "1"):
        assert ship(client, w, parts, {"b": q}).status_code == 201
        stock(client, w)
    cogs = [Decimal(s["value"]) for s in client.get(f"/sales-orders/{parts['id']}/shipments", headers=w["h"]).json()]
    assert sum(cogs) == Decimal("10.01") == Decimal(client.get(f"/sales-orders/{whole['id']}/shipments",
                                                              headers=w["h"]).json()[0]["value"])
    assert stock(client, w)["A"] == stock(client, w)["B"] == (0, 0, 0)


def test_a_split_at_an_average_that_is_not_a_whole_paisa_differs_by_at_most_a_paisa_and_loses_nothing(client):
    """4 units worth 0.10 (0.025 each): 1 then 2 issue 0.02 + 0.05 = 0.07, 3 at once 0.08. Each issue is valued to the
    paisa; the difference stays in stock value and leaves with the last unit. COGS + stock left = value received."""
    w = company(client)
    receive(client, w, {"a": ("2", "0.02"), "b": ("2", "0.02")})
    receive(client, w, {"a": ("2", "0.03"), "b": ("2", "0.03")})     # 4 units worth 0.10 each
    whole, parts = order(client, w, {"a": "3"}), order(client, w, {"b": "3"})
    assert ship(client, w, whole, {"a": "3"}).status_code == 201
    assert ship(client, w, parts, {"b": "1"}).status_code == 201
    assert ship(client, w, parts, {"b": "2"}).status_code == 201
    end = stock(client, w)
    value = lambda so: sum((Decimal(s["value"]) for s in client.get(f"/sales-orders/{so['id']}/shipments",
                                                                      headers=w["h"]).json()), Decimal("0"))
    assert (value(whole), value(parts)) == (Decimal("0.08"), Decimal("0.07"))
    assert abs(value(whole) - value(parts)) <= Decimal("0.01")
    assert value(whole) + end["A"][2] == value(parts) + end["B"][2] == Decimal("0.10")
    assert end["A"][:2] == end["B"][:2] == (Decimal("1"), Decimal("0"))


def test_reversing_one_shipment_brings_back_and_reserves_only_its_quantities(client):
    w = company(client)
    receive(client, w, {"a": ("20", "10"), "b": ("20", "5")})
    so = order(client, w, {"a": "10", "b": "6"})
    first = ship(client, w, so, {"a": "4", "b": "6"}).json()
    second = ship(client, w, so, {"a": "3"}).json()
    before = stock(client, w)
    assert before["A"] == (Decimal("13"), Decimal("3"), Decimal("130.00"))
    acct = user(client, w, "acct@acme.com", "accountant")
    r = client.post(f"/sales-orders/{so['id']}/shipments/{first['id']}/reverse", headers=acct, json=REASON)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["status"] == "partially_shipped"
    assert {l["item_id"]: (l["shipped_qty"], l["to_ship"]) for l in got["lines"]} == {
        w["a"]: ("3.0000", "7.0000"), w["b"]: ("0.0000", "6.0000")}
    after = stock(client, w)
    assert after["A"] == (Decimal("17"), Decimal("7"), Decimal("170.00"))   # 4 back, reserved again with the 3 left
    assert after["B"] == (Decimal("20"), Decimal("6"), Decimal("100.00"))
    shipments = client.get(f"/sales-orders/{so['id']}/shipments", headers=w["h"]).json()
    assert [(s["id"], s["status"]) for s in shipments] == [(first["id"], "reversed"), (second["id"], "posted")]
    # the rest ships again, the order is shipped, then invoiced and paid as before
    assert ship(client, w, so, {"a": "7", "b": "6"}).status_code == 201
    stock(client, w)
    for step, body in (("invoice", None), ("payments", {"amount": client.get(f"/sales-orders/{so['id']}",
                                                                               headers=w["h"]).json()["total"]})):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"], json=body).status_code == 200
    assert client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()["status"] == "paid"
    stock(client, w)


def test_reversing_every_shipment_confirms_the_order_again_and_it_can_be_cancelled(client):
    w = company(client)
    receive(client, w, {"a": ("10", "10")})
    so = order(client, w, {"a": "5"})
    ids = [ship(client, w, so, {"a": q}).json()["id"] for q in ("2", "3")]
    acct = user(client, w, "acct@acme.com", "accountant")
    assert client.post(f"/sales-orders/{so['id']}/cancel", headers=w["h"], json={"reason": "too late"}).status_code == 409
    for shipment in ids:   # the later one first, then the earlier: any order
        r = client.post(f"/sales-orders/{so['id']}/shipments/{shipment}/reverse", headers=acct, json=REASON)
        assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    assert stock(client, w)["A"] == (Decimal("10"), Decimal("5"), Decimal("100.00"))
    assert client.post(f"/sales-orders/{so['id']}/cancel", headers=w["h"], json={"reason": "too late"}).status_code == 200
    assert stock(client, w)["A"] == (Decimal("10"), Decimal("0"), Decimal("100.00"))


def test_a_shipment_reversal_is_dated_on_or_after_the_orders_last_posting(client, books_at):
    """The order's postings stay in date order: reversing an older shipment after a later one is dated no earlier than
    the later one (409 otherwise)."""
    w = company(client)
    books_at("2026-12-10T06:00:00+00:00")
    receive(client, w, {"a": ("10", "10")})
    so = order(client, w, {"a": "5"})
    first = ship(client, w, so, {"a": "2"}).json()
    books_at("2026-12-12T06:00:00+00:00")
    assert ship(client, w, so, {"a": "1"}).status_code == 201
    acct = user(client, w, "acct@acme.com", "accountant")
    path = f"/sales-orders/{so['id']}/shipments/{first['id']}/reverse"
    r = client.post(path, headers=acct, json={**REASON, "posting_date": "2026-12-11"})
    assert r.status_code == 409 and r.json()["error"] == "This document already has a later posting", r.text
    assert client.post(path, headers=acct, json={**REASON, "posting_date": "2026-12-12"}).status_code == 200
    stock(client, w)


def test_line_ids_in_answers_and_the_shipments_one_order_has(client):
    """R12 (a): each order line's id, what has shipped and what is left, in every answer (additive)."""
    w = company(client)
    receive(client, w, {"a": ("10", "10")})
    so = order(client, w, {"a": "5"})
    [line] = so["lines"]
    assert (line["shipped_qty"], line["to_ship"]) == ("0.0000", "5.0000") and isinstance(line["id"], int)
    ship(client, w, so, {"a": "2"})
    listed = next(o for o in client.get("/sales-orders", headers=w["h"]).json() if o["id"] == so["id"])
    assert listed["lines"] == [{"id": line["id"], "item_id": w["a"], "qty": "5.0000", "unit_price": "100.00",
                                "shipped_qty": "2.0000", "to_ship": "3.0000",
                                # a cancelled rest and what invoices bill (roadmap 1.5)
                                "cancelled_qty": "0.0000", "invoiced_qty": "0.0000",
                                "returned_qty": "0.0000",       # what returns brought back (roadmap 1.7)
                                # GST frozen on the line (roadmap 1.4): 18 %, within the company's state
                                "hsn_code": None, "gst_rate": "18.00", "taxable_value": "500.00", "cgst": "45.00",
                                "sgst": "45.00", "igst": "0.00", "line_total": "590.00"}]
    assert listed["status"] == "partially_shipped"
    assert [o["id"] for o in client.get("/sales-orders", headers=w["h"], params={"status": "partially_shipped"}).json()] \
        == [so["id"]]


def test_the_db_never_counts_more_shipped_than_ordered(client):
    from app.core.db import engine
    w = company(client)
    receive(client, w, {"a": ("10", "10")})
    so = order(client, w, {"a": "5"})
    ship(client, w, so, {"a": "5"})
    if engine.dialect.name == "postgresql":
        with engine.connect() as c, pytest.raises(sa.exc.IntegrityError, match="ck_so_lines_shipped"):
            c.execute(sa.text("UPDATE so_lines SET shipped_qty = 6 WHERE so_id = :s"), {"s": so["id"]})
