"""The GST summary (roadmap 1.4): GET /reports/gst?from=&to= gives the output tax of the invoices posted in the range
by rate, intra/inter and B2B/B2C (orders from before 1.4 apart, flat), the input tax of the supplier bills posted in it
(less those reversed in it) by rate and intra/inter, the net per type, and each total against its account's movement."""
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import gstin, signup, user

NOV, DEC = "2026-11-15T06:00:00+00:00", "2026-12-10T06:00:00+00:00"


@pytest.fixture
def shop(client, books_at):
    """A Maharashtra company. In November: goods received from a supplier in its state and one in Karnataka, and one
    sale to a consumer invoiced. In December: both bills, a Karnataka bill reversed, sales to a consumer (B2C) and a
    business (B2B) in the state and to a Karnataka business, an order from before 1.4 (flat), all invoiced."""
    books_at(NOV)
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, **{s: mk("/items", {"sku": s, "name": s.title(), "kind": "raw", "gst_rate": r})
                    for s, r in (("SALT", "0"), ("CHIPS", "5"), ("WIDGET", "18"), ("SODA", "40"))}}
    w["wh"] = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    w["pune"] = mk("/partners", {"kind": "vendor", "name": "Pune Spices", "gstin": gstin("27", "PQRST6789K")})
    w["mills"] = mk("/partners", {"kind": "vendor", "name": "Karnataka Mills", "gstin": gstin("29")})
    w["walk_in"] = mk("/partners", {"kind": "customer", "name": "Walk-in", "state_code": "27"})
    w["mart"] = mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "gstin": gstin("27", "LMNOP4321Q")})
    w["blr"] = mk("/partners", {"kind": "customer", "name": "Bengaluru Foods", "gstin": gstin("29", "WXYZA9876B")})
    pune = received(client, w, "pune", {"CHIPS": "10", "WIDGET": "10", "SODA": "10"})
    mills = received(client, w, "mills", {"SALT": "20", "CHIPS": "10"})
    extra = received(client, w, "mills", {"SODA": "1"}, price="50.00")
    sell(client, w, "walk_in", {"SALT": "1"})                                  # November: outside December
    books_at(DEC)
    for po in (pune, mills, extra):
        r = client.post(f"/purchase-orders/{po['id']}/bills", headers=h, json={
            "vendor_ref": f"INV-{po['id']}", "bill_date": "2026-12-10",
            "lines": [{"line_id": ln["id"], "qty": ln["qty"], "unit_price": ln["unit_price"]} for ln in po["lines"]]})
        assert r.status_code == 201, r.text
        w[f"bill_{po['id']}"] = r.json()
    twice = w[f"bill_{extra['id']}"]
    r = client.post(f"/purchase-orders/{extra['id']}/bills/{twice['id']}/reverse", headers=h, json={"reason": "billed twice"})
    assert r.status_code == 200, r.text
    sell(client, w, "walk_in", {"CHIPS": "1"})
    sell(client, w, "mart", {"WIDGET": "1"})
    sell(client, w, "blr", {"SODA": "1", "CHIPS": "1"})
    flat = sell(client, w, "walk_in", {"SALT": "1"}, invoice=False)
    from app.core.db import engine
    with engine.begin() as c:                                                   # an order from before 1.4
        c.execute(sa.text("UPDATE so_lines SET hsn_code = NULL, gst_rate = NULL, taxable_value = NULL, cgst = NULL, "
                          "sgst = NULL, igst = NULL WHERE so_id = :s"), {"s": flat})
        c.execute(sa.text("UPDATE sales_orders SET tax_mode = 'flat', place_of_supply = NULL, supply = NULL, "
                          "customer_gstin = NULL, tax_total = 18 WHERE id = :s"), {"s": flat})
    for step in ("confirm", "ship", "invoice"):
        assert client.post(f"/sales-orders/{flat}/{step}", headers=h).status_code == 200
    return w


def received(client, w, vendor, qtys: dict, price="10.00") -> dict:
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w[vendor], "lines": [
        {"item_id": w[s], "qty": q, "unit_price": price} for s, q in qtys.items()]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]})
    assert r.status_code == 200, r.text
    return po


def sell(client, w, customer, qtys: dict, invoice=True) -> int:
    """An order of qtys at 100.00 each, confirmed and shipped (and invoiced)."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"], "lines": [
        {"item_id": w[s], "qty": q, "unit_price": "100.00"} for s, q in qtys.items()]}).json()
    for step in ("confirm", "ship", "invoice") if invoice else ():
        r = client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"])
        assert r.status_code == 200, r.text
    return so["id"]


def summary(client, h, start="2026-12-01", end="2026-12-31"):
    r = client.get("/reports/gst", headers=h, params={"from": start, "to": end})
    assert r.status_code == 200, r.text
    return r.json()


def test_output_tax_by_rate_type_and_b2b_or_b2c_input_tax_less_reversals_and_the_net(client, shop):
    got = summary(client, shop["h"])
    assert got["output"]["rows"] == [                                          # by rate as a number, then supply, kind
        {"rate": "5.00", "supply": "inter", "kind": "B2B", "taxable": "100.00", "cgst": "0.00", "sgst": "0.00", "igst": "5.00"},
        {"rate": "5.00", "supply": "intra", "kind": "B2C", "taxable": "100.00", "cgst": "2.50", "sgst": "2.50", "igst": "0.00"},
        {"rate": "18.00", "supply": "intra", "kind": "B2B", "taxable": "100.00", "cgst": "9.00", "sgst": "9.00", "igst": "0.00"},
        {"rate": "40.00", "supply": "inter", "kind": "B2B", "taxable": "100.00", "cgst": "0.00", "sgst": "0.00", "igst": "40.00"}]
    assert got["output"]["totals"] == {"taxable": "400.00", "cgst": "11.50", "sgst": "11.50", "igst": "45.00"}
    assert got["output"]["flat"] == {"taxable": "100.00", "tax": "18.00"}
    # Pune (same state): CHIPS 2.50 + 2.50, WIDGET 9 + 9, SODA 20 + 20; Karnataka: SALT 0 (200), CHIPS IGST 5; the
    # reversed bill (SODA from Karnataka, 50 at 40 %) cancels out and has no row
    assert got["input"]["rows"] == [
        {"rate": "0.00", "supply": "inter", "taxable": "200.00", "cgst": "0.00", "sgst": "0.00", "igst": "0.00"},
        {"rate": "5.00", "supply": "inter", "taxable": "100.00", "cgst": "0.00", "sgst": "0.00", "igst": "5.00"},
        {"rate": "5.00", "supply": "intra", "taxable": "100.00", "cgst": "2.50", "sgst": "2.50", "igst": "0.00"},
        {"rate": "18.00", "supply": "intra", "taxable": "100.00", "cgst": "9.00", "sgst": "9.00", "igst": "0.00"},
        {"rate": "40.00", "supply": "intra", "taxable": "100.00", "cgst": "20.00", "sgst": "20.00", "igst": "0.00"}]
    assert got["input"]["totals"] == {"taxable": "600.00", "cgst": "31.50", "sgst": "31.50", "igst": "5.00"}
    assert got["net"] == {"cgst": "-20.00", "sgst": "-20.00", "igst": "40.00"}
    assert got["accounts"] == {"2100": "-18.00", "2101": "-11.50", "2102": "-11.50", "2103": "-45.00",
                               "1401": "31.50", "1402": "31.50", "1403": "5.00"}
    assert got["matches"] is True and (got["from"], got["to"]) == ("2026-12-01", "2026-12-31")


def test_the_range_decides_what_is_counted(client, shop):
    nov = summary(client, shop["h"], "2026-11-01", "2026-11-30")
    assert nov["output"]["rows"] == [{"rate": "0.00", "supply": "intra", "kind": "B2C", "taxable": "100.00",
                                      "cgst": "0.00", "sgst": "0.00", "igst": "0.00"}]
    assert nov["input"]["rows"] == [] and nov["matches"] is True                # receipts carry no GST; bills came in Dec
    day = summary(client, shop["h"], "2026-12-11", "2026-12-11")
    assert (day["output"]["rows"], day["input"]["rows"], day["output"]["flat"]) == ([], [], {"taxable": "0.00", "tax": "0.00"})


def test_an_order_keeps_its_customers_gstin_as_it_was(client, shop):
    """B2B or B2C is what the order said: a GSTIN added to the customer later does not move it."""
    w = shop
    assert client.patch(f"/partners/{w['walk_in']}", headers=w["h"], json={"gstin": gstin("27", "QQQQQ1111Q")}).status_code == 200
    got = summary(client, w["h"])
    assert [r["kind"] for r in got["output"]["rows"] if r["supply"] == "intra" and r["rate"] == "5.00"] == ["B2C"]
    orders = client.get("/sales-orders", headers=w["h"]).json()
    assert {(o["customer_gstin"], o["b2b"]) for o in orders if o["customer_id"] == w["walk_in"] and o["tax_mode"] == "line"} \
        == {(None, False)}


def test_who_may_read_it_and_bad_ranges(client, shop):
    w = shop
    acct = user(client, w, "acct@acme.com", "accountant")
    assert summary(client, acct)["matches"] is True
    assert client.get("/reports/gst", headers=user(client, w, "s@acme.com", "sales"),
                      params={"from": "2026-12-01", "to": "2026-12-31"}).status_code == 403
    r = client.get("/reports/gst", headers=w["h"], params={"from": "2026-12-31", "to": "2026-12-01"})
    assert r.status_code == 422 and r.json()["error"] == "The start date is after the end date"
    assert client.get("/reports/gst", headers=w["h"], params={"from": "2026-12-01"}).status_code == 422
    other = signup(client, "Other Co", "boss@other.com")
    empty = summary(client, other)
    assert (empty["output"]["rows"], empty["input"]["rows"], empty["matches"]) == ([], [], True)
    assert empty["net"] == {"cgst": "0.00", "sgst": "0.00", "igst": "0.00"}
