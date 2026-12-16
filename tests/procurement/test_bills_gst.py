"""GST on supplier bills and the input tax credit (roadmap 1.4). Each bill line carries the rate on the supplier's
invoice (default the item's; an unregistered supplier charges none), its HSN code and CGST + SGST or IGST from the
supplier's state against the company's. Receipts, GRNI and inventory stay net; the price variance compares net
amounts; the bill posts Dr 2200 GRNI (net received value) / Dr or Cr 5100 PPV / Dr 1401 Input CGST, 1402 Input
SGST/UTGST, 1403 Input IGST / Cr 2000 AP (net + tax). Mixed rates 0, 5, 18 and 40 % (GST 2.0)."""
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import gstin, signup, user

RATES = {"SALT": "0", "CHIPS": "5", "WIDGET": "18", "SODA": "40"}


@pytest.fixture
def shop(client):
    """A Maharashtra company with items at 0, 5, 18 and 40 %, a registered supplier in its state, one in Karnataka and
    an unregistered farmer."""
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, **{sku: mk("/items", {"sku": sku, "name": sku.title(), "kind": "raw", "gst_rate": rate, "hsn_code": "2501"})
                    for sku, rate in RATES.items()}}
    w["wh"] = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    w["pune"] = mk("/partners", {"kind": "vendor", "name": "Pune Spices", "gstin": gstin("27", "PQRST6789K")})
    w["ka"] = mk("/partners", {"kind": "vendor", "name": "Karnataka Mills", "gstin": gstin("29")})
    w["farmer"] = mk("/partners", {"kind": "vendor", "name": "Farmer", "state_code": "27"})      # no GSTIN
    return w


def received(client, w, vendor, price="10.00", qty="10") -> dict:
    """A PO from vendor of qty of each item at price, approved and received at MAIN."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w[vendor], "lines": [
        {"item_id": w[sku], "qty": qty, "unit_price": price} for sku in RATES]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]})
    assert r.status_code == 200, r.text
    return po


def bill(client, w, po, price="10.00", ref="INV-1", rates=None, h=None, path="bills"):
    """Bills every line of po at price; rates: {sku: rate on the supplier's invoice}."""
    sku = {w[s]: s for s in RATES}
    lines = [{"line_id": ln["id"], "qty": ln["qty"], "unit_price": price,
              **({"gst_rate": rates[sku[ln["item_id"]]]} if rates and sku[ln["item_id"]] in rates else {})} for ln in po["lines"]]
    return client.post(f"/purchase-orders/{po['id']}/{path}", headers=h or w["h"],
                       json={"vendor_ref": ref, "bill_date": today(client, w), "lines": lines})


def today(client, w) -> str:
    return client.get("/periods", headers=w["h"]).json()["today"]


def by_item(w, b) -> dict:
    sku = {w[s]: s for s in RATES}
    return {sku[ln["item_id"]]: ln for ln in b["lines"]}


def balances(client, w) -> dict:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()
    rows = {r["code"]: D(r["balance"]) for r in tb["accounts"]}
    assert sum(rows.values(), D("0")) == 0
    stock = sum((D(r["value"]) for r in client.get("/reports/stock", headers=w["h"]).json()), D("0"))
    assert rows["1200"] == stock                                                    # inventory stays net of GST
    grni = client.get("/reports/grni", headers=w["h"]).json()
    assert D(grni["total"]) == D(grni["account_balance"]) == -rows["2200"]
    payables = client.get("/reports/payables", headers=w["h"]).json()
    assert D(payables["total"]) == D(payables["account_balance"])
    return rows


def test_a_registered_supplier_in_the_state_charges_cgst_and_sgst_taken_as_input_credit(client, shop):
    w = shop
    po = received(client, w, "pune")
    r = bill(client, w, po)
    assert r.status_code == 201, r.text
    b = r.json()
    assert (b["status"], b["supply"], b["net_total"], b["cgst_total"], b["sgst_total"], b["igst_total"], b["tax_total"],
            b["value"], b["variance"]) == ("posted", "intra", "400.00", "31.50", "31.50", "0.00", "63.00", "463.00", "0.00")
    expect = {"SALT": ("0.00", "0.00"), "CHIPS": ("5.00", "2.50"), "WIDGET": ("18.00", "9.00"), "SODA": ("40.00", "20.00")}
    for sku, ln in by_item(w, b).items():
        assert (ln["gst_rate"], ln["hsn_code"], ln["value"], ln["cgst"], ln["sgst"], ln["igst"]) == \
            (expect[sku][0], "2501", "100.00", expect[sku][1], expect[sku][1], "0.00"), sku
    got = balances(client, w)
    assert (got["1401"], got["1402"], got["1403"], got["2000"], got["2200"], got.get("5100", D("0"))) == \
        (D("31.50"), D("31.50"), D("0"), D("-463.00"), D("0"), D("0"))
    assert got["1200"] == D("400.00")


def test_a_supplier_in_another_state_charges_igst(client, shop):
    w = shop
    b = bill(client, w, received(client, w, "ka")).json()
    assert (b["supply"], b["cgst_total"], b["igst_total"], b["value"]) == ("inter", "0.00", "63.00", "463.00")
    assert {s: ln["igst"] for s, ln in by_item(w, b).items()} == {"SALT": "0.00", "CHIPS": "5.00", "WIDGET": "18.00", "SODA": "40.00"}
    got = balances(client, w)
    assert (got["1401"], got["1402"], got["1403"], got["2000"]) == (D("0"), D("0"), D("63.00"), D("-463.00"))


def test_the_rate_on_the_suppliers_invoice_wins_over_the_items(client, shop):
    w = shop
    b = bill(client, w, received(client, w, "pune"), rates={"CHIPS": "18", "SODA": "0.25"}).json()
    lines = by_item(w, b)
    assert (lines["CHIPS"]["gst_rate"], lines["CHIPS"]["cgst"]) == ("18.00", "9.00")
    assert (lines["SODA"]["gst_rate"], lines["SODA"]["cgst"]) == ("0.25", "0.13")       # 100 x 0.125 % = 0.125 -> half up
    assert {i["sku"]: i["gst_rate"] for i in client.get("/items", headers=w["h"]).json()}["CHIPS"] == "5.00"   # unchanged
    r = bill(client, w, received(client, w, "pune"), ref="INV-2", rates={"CHIPS": "40.01"})
    assert r.status_code == 422


def test_an_unregistered_supplier_charges_no_gst(client, shop):
    w = shop
    po = received(client, w, "farmer")
    r = bill(client, w, po, rates={"CHIPS": "5"})
    assert r.status_code == 422 and r.json()["error"] == "An unregistered supplier charges no GST"
    b = bill(client, w, po).json()                                              # default: no tax, whatever the item's
    assert (b["tax_total"], b["value"], b["supply"]) == ("0.00", "400.00", None)
    assert {ln["gst_rate"] for ln in b["lines"]} == {"0.00"}
    got = balances(client, w)
    assert (got["1401"], got["1403"], got["2000"]) == (D("0"), D("0"), D("-400.00"))


def test_the_price_variance_compares_net_amounts_only(client, shop):
    """Billed at 10.10 against 10.00 ordered (within the 2 % limit): the variance is the net difference, 4 x 1.00; the
    tax on the higher price is input credit, never variance."""
    w = shop
    b = bill(client, w, received(client, w, "pune"), price="10.10").json()
    assert (b["status"], b["net_total"], b["variance"], b["tax_total"]) == ("posted", "404.00", "4.00", "63.64")
    # per line on 101.00: 0; 2.53 + 2.53 (2.525 half up); 9.09 + 9.09; 20.20 + 20.20
    got = balances(client, w)
    assert (got["5100"], got["1401"] + got["1402"], got["2000"]) == (D("4.00"), D("63.64"), D("-467.64"))


def test_a_held_bill_posts_its_input_tax_only_when_approved(client, shop):
    w = shop
    b = bill(client, w, received(client, w, "pune"), price="12.00").json()      # 20 % above the order: held
    assert (b["status"], b["tax_total"], b["value"]) == ("held", "75.60", "555.60")
    assert balances(client, w)["1401"] == 0
    approver = user(client, w, "ap@acme.com", "approver")
    r = client.post(f"/purchase-orders/{b['po_id']}/bills/{b['id']}/approve", headers=approver)
    assert r.status_code == 200, r.text
    got = balances(client, w)
    assert (got["1401"], got["1402"], got["5100"], got["2000"]) == (D("37.80"), D("37.80"), D("80.00"), D("-555.60"))


def test_reversing_a_bill_reverses_its_input_tax_exactly(client, shop):
    w = shop
    po = received(client, w, "ka")
    b = bill(client, w, po).json()
    before = balances(client, w)
    r = client.post(f"/purchase-orders/{po['id']}/bills/{b['id']}/reverse", headers=w["h"], json={"reason": "wrong invoice"})
    assert r.status_code == 200, r.text
    after = balances(client, w)
    assert (after["1403"], after["2000"], after["2200"]) == (D("0"), D("0"), D("-400.00"))
    assert before["1403"] == D("63.00")


def test_the_supplier_is_paid_the_net_plus_the_tax(client, shop):
    w = shop
    po = received(client, w, "pune")
    bill(client, w, po)
    r = client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "463.01"})
    assert r.status_code == 409 and r.json()["detail"]["due"] == "463.00"
    assert client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "463.00"}).status_code == 200
    got = balances(client, w)
    assert (got["2000"], got["1000"]) == (D("0"), D("-463.00"))


def test_a_preview_shows_the_bill_as_it_would_be_and_writes_nothing(client, shop):
    """So the person matches the supplier's printed total before saving (the rule stays in the server)."""
    w = shop
    po = received(client, w, "pune")
    r = bill(client, w, po, path="bills/preview")
    assert r.status_code == 200, r.text
    p = r.json()
    assert (p["supply"], p["net_total"], p["cgst_total"], p["tax_total"], p["value"], p["held"]) == \
        ("intra", "400.00", "31.50", "63.00", "463.00", False)
    assert client.get(f"/purchase-orders/{po['id']}/bills", headers=w["h"]).json() == []
    assert all(ln["billed_qty"] == "0.0000" for ln in client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()["lines"])
    held = bill(client, w, po, price="12.00", path="bills/preview").json()
    assert held["held"] is True and {tuple(ln["held_for"]) for ln in held["lines"]} == {("price_pct",)}
    made = bill(client, w, po).json()
    assert made["number"].endswith("00001")                                    # the preview took no number
    assert [{k: ln[k] for k in ("po_line_id", "gst_rate", "cgst", "sgst", "igst", "value")} for ln in made["lines"]] == \
        [{k: ln[k] for k in ("po_line_id", "gst_rate", "cgst", "sgst", "igst", "value")} for ln in p["lines"]]
    assert bill(client, w, po, path="bills/preview", h=user(client, w, "s@acme.com", "sales")).status_code == 403


def test_a_company_without_a_gstin_records_no_bill_until_it_sets_one(client, shop):
    w = shop
    po = received(client, w, "pune")
    from app.core.db import engine
    with engine.begin() as c:
        c.execute(sa.text("UPDATE tenants SET gstin = NULL, gst_state_code = NULL"))
    r = bill(client, w, po)
    assert r.status_code == 409 and r.json()["detail"] == {"code": "gstin_missing"}
    assert client.patch("/company/settings", headers=w["h"], json={"gstin": "27AAPFU0939F1ZV"}).status_code == 200
    assert bill(client, w, po).status_code == 201
