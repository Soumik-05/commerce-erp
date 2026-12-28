"""GST on sales orders (roadmap 1.4). Tax is computed per line when the order is made, from each item's rate at that
moment, and frozen on the line with its HSN code: the company's state against the place of supply (the customer's
state, or the ship-to state the request gives) decides CGST + SGST (each half, equal to the paisa) or IGST. The order's
amounts are sums of its lines'. The invoice posts Dr 1100 / Cr 4000 / Cr 2101 CGST, 2102 SGST/UTGST, 2103 IGST. Orders
from before 1.4 keep their flat tax and invoice it to 2100. Mixed rates 0, 5, 18 and 40 % (GST 2.0)."""
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import gstin, signup

KA = gstin("29")                      # a customer registered in Karnataka; the company is in Maharashtra (27)
LINES = [("SALT", "2", "45.00"), ("CHIPS", "3", "33.33"), ("WIDGET", "1", "199.99"), ("SODA", "1", "1000.00")]
RATES = {"SALT": "0", "CHIPS": "5", "WIDGET": "18", "SODA": "40"}
# per line: taxable value, CGST (= SGST) within Maharashtra, IGST to Karnataka
WITHIN = {"SALT": ("90.00", "0.00"), "CHIPS": ("99.99", "2.50"), "WIDGET": ("199.99", "18.00"), "SODA": ("1000.00", "200.00")}
ACROSS = {"SALT": "0.00", "CHIPS": "5.00", "WIDGET": "36.00", "SODA": "400.00"}   # 4.9995, 35.9982 -> half up


@pytest.fixture
def shop(client):
    """A Maharashtra company with items at 0, 5, 18 and 40 %, 100 of each in stock, a customer in its own state and
    one in Karnataka."""
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, **{sku: mk("/items", {"sku": sku, "name": sku.title(), "kind": "raw", "gst_rate": rate, "hsn_code": "2501"})
                    for sku, rate in RATES.items()}}
    w["wh"] = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    w["vendor"] = mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"})
    w["mh"] = mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27"})
    w["ka"] = mk("/partners", {"kind": "customer", "name": "Bengaluru Foods", "gstin": KA})
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w[sku], "qty": "100", "unit_price": "10"} for sku in RATES]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={
        "warehouse_id": w["wh"], "lines": [{"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]})
    assert r.status_code == 200, r.text
    return w


def order(client, w, customer, lines=LINES, **extra):
    return client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"],
                       "lines": [{"item_id": w[sku], "qty": q, "unit_price": p} for sku, q, p in lines], **extra})


def by_item(w, so) -> dict:
    sku = {w[s]: s for s in RATES}
    return {sku[ln["item_id"]]: ln for ln in so["lines"]}


def balances(client, w) -> dict:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()
    rows = {r["code"]: D(r["balance"]) for r in tb["accounts"]}
    assert sum(rows.values(), D("0")) == 0                                       # debits equal credits
    return rows


def invoiced(client, w, so_id):
    for step in ("confirm", "ship", "invoice"):
        r = client.post(f"/sales-orders/{so_id}/{step}", headers=w["h"])
        assert r.status_code == 200, r.text
    return r.json()


def test_within_the_state_each_line_has_cgst_and_sgst_equal_to_the_paisa(client, shop):
    w = shop
    r = order(client, w, "mh")
    assert r.status_code == 201, r.text
    so = r.json()
    assert (so["place_of_supply"], so["supply"], so["tax_mode"]) == ("27", "intra", "line")
    for sku, ln in by_item(w, so).items():
        taxable, half = WITHIN[sku]
        assert (ln["gst_rate"], ln["hsn_code"], ln["taxable_value"], ln["cgst"], ln["sgst"], ln["igst"]) == \
            (f"{D(RATES[sku]):.2f}", "2501", taxable, half, half, "0.00"), sku
        assert D(ln["line_total"]) == D(taxable) + 2 * D(half)
    assert (so["net_total"], so["cgst_total"], so["sgst_total"], so["igst_total"], so["tax_total"], so["total"]) == \
        ("1389.98", "220.50", "220.50", "0.00", "441.00", "1830.98")


def test_across_states_each_line_has_igst(client, shop):
    w = shop
    so = order(client, w, "ka").json()
    assert (so["place_of_supply"], so["supply"]) == ("29", "inter")
    for sku, ln in by_item(w, so).items():
        assert (ln["taxable_value"], ln["cgst"], ln["sgst"], ln["igst"]) == (WITHIN[sku][0], "0.00", "0.00", ACROSS[sku]), sku
    assert (so["net_total"], so["cgst_total"], so["igst_total"], so["tax_total"], so["total"]) == \
        ("1389.98", "0.00", "441.00", "441.00", "1830.98")


def test_the_place_of_supply_is_the_ship_to_state_when_the_order_gives_one(client, shop):
    """Goods delivered to Karnataka for a Maharashtra customer: IGST. The storefront and marketplaces send it."""
    w = shop
    so = order(client, w, "mh", [("CHIPS", "3", "33.33")], place_of_supply="29").json()
    assert (so["place_of_supply"], so["supply"], so["lines"][0]["igst"], so["lines"][0]["cgst"]) == ("29", "inter", "5.00", "0.00")
    so = order(client, w, "ka", [("CHIPS", "3", "33.33")], place_of_supply="27").json()
    assert (so["supply"], so["lines"][0]["cgst"]) == ("intra", "2.50")


@pytest.mark.parametrize("place, status, error", [("25", 422, "Not a GST state code: 25"), ("7", 422, None),
                                                  ("99", 422, "Not a GST state code: 99")])
def test_a_place_of_supply_must_be_a_gst_state(client, shop, place, status, error):
    r = order(client, shop, "mh", place_of_supply=place)
    assert r.status_code == status, r.text
    if error:
        assert r.json()["error"] == error


def test_invoices_post_their_tax_to_the_output_accounts_and_the_books_balance(client, shop):
    w = shop
    before = balances(client, w)
    assert {c: before.get(c, D("0")) for c in ("2100", "2101", "2102", "2103")} == {c: 0 for c in ("2100", "2101", "2102", "2103")}
    invoiced(client, w, order(client, w, "mh").json()["id"])
    got = balances(client, w)
    assert (got["2101"], got["2102"], got["2103"], got["2100"]) == (D("-220.50"), D("-220.50"), D("0"), D("0"))
    assert (got["1100"], got["4000"]) == (D("1830.98"), D("-1389.98"))
    invoiced(client, w, order(client, w, "ka").json()["id"])
    got = balances(client, w)
    assert (got["2101"], got["2102"], got["2103"]) == (D("-220.50"), D("-220.50"), D("-441.00"))
    assert (got["1100"], got["4000"]) == (D("3661.96"), D("-2779.96"))
    entries = client.get("/reports/journals", headers=w["h"], params={"ref_type": "INVOICE"}).json()
    accounts = [sorted((ln["account"], ln["debit"], ln["credit"]) for ln in e["lines"]) for e in entries]
    assert accounts == [   # newest first: the inter-state invoice has no CGST or SGST line
        [("1100", "1830.98", "0.00"), ("2103", "0.00", "441.00"), ("4000", "0.00", "1389.98")],
        [("1100", "1830.98", "0.00"), ("2101", "0.00", "220.50"), ("2102", "0.00", "220.50"), ("4000", "0.00", "1389.98")]]
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    stock = sum((D(r["value"]) for r in client.get("/reports/stock", headers=w["h"]).json()), D("0"))
    assert got["1200"] == stock                                                    # GST never touches inventory


def test_a_rate_or_hsn_change_on_an_item_does_not_change_an_existing_order(client, shop):
    w = shop
    so = order(client, w, "mh", [("CHIPS", "3", "33.33")]).json()
    r = client.patch(f"/items/{w['CHIPS']}", headers=w["h"], json={"gst_rate": "18", "hsn_code": "20052000"})
    assert r.status_code == 200
    again = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert again == {**so, "can_cancel": True}                    # the line keeps 5 %, HSN 2501 (can_cancel: 1.11)
    assert (again["lines"][0]["gst_rate"], again["lines"][0]["hsn_code"], again["tax_total"]) == ("5.00", "2501", "5.00")
    invoiced(client, w, so["id"])
    assert balances(client, w)["2101"] == D("-2.50")                               # posted at the frozen 5 %
    new = order(client, w, "mh", [("CHIPS", "3", "33.33")]).json()
    assert (new["lines"][0]["gst_rate"], new["lines"][0]["hsn_code"], new["tax_total"]) == ("18.00", "20052000", "18.00")


def owner_sql(statement: str, **params):
    """As the database owner, what the code never writes (data from before 1.4)."""
    from app.core.db import engine
    with engine.begin() as c:
        c.execute(sa.text(statement), params)


def test_a_company_without_a_gstin_makes_no_order_until_it_sets_one(client, shop):
    """Companies from before 1.4 have no GSTIN: no silent fallback, a 409 naming what to do."""
    w = shop
    owner_sql("UPDATE tenants SET gstin = NULL, gst_state_code = NULL")
    r = order(client, w, "mh")
    assert r.status_code == 409 and r.json() == {"error": "Set the company's GSTIN in company settings first",
                                                 "detail": {"code": "gstin_missing"}}
    assert client.get("/sales-orders", headers=w["h"]).json() == []
    assert client.patch("/company/settings", headers=w["h"], json={"gstin": "27AAPFU0939F1ZV"}).status_code == 200
    assert order(client, w, "mh").status_code == 201


def test_a_customer_without_a_state_needs_a_place_of_supply(client, shop):
    w = shop
    owner_sql("UPDATE partners SET state_code = NULL WHERE id = :p", p=w["mh"])     # a customer from before 1.4
    r = order(client, w, "mh")
    assert r.status_code == 422 and r.json()["error"] == \
        "A place of supply is needed: set the customer's GST state, or give place_of_supply"
    assert order(client, w, "mh", place_of_supply="27").status_code == 201


def test_an_order_from_before_per_line_gst_keeps_its_flat_tax_and_invoices_it_to_2100(client, shop):
    """Orders made before 1.4 were taxed at the company's flat rate on the order total: kept as agreed, posted to 2100
    as before, with no per-line tax."""
    w = shop
    so = order(client, w, "mh", [("CHIPS", "10", "100.00")]).json()
    owner_sql("UPDATE so_lines SET hsn_code = NULL, gst_rate = NULL, taxable_value = NULL, cgst = NULL, sgst = NULL, "
              "igst = NULL WHERE so_id = :s", s=so["id"])
    owner_sql("UPDATE sales_orders SET tax_mode = 'flat', place_of_supply = NULL, supply = NULL, tax_total = 180 "
              "WHERE id = :s", s=so["id"])
    flat = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert (flat["tax_mode"], flat["place_of_supply"], flat["cgst_total"], flat["tax_total"], flat["total"]) == \
        ("flat", None, None, "180.00", "1180.00")
    assert (flat["lines"][0]["gst_rate"], flat["lines"][0]["cgst"]) == (None, None)
    invoiced(client, w, so["id"])
    got = balances(client, w)
    assert (got["2100"], got.get("2101", D("0")), got["1100"]) == (D("-180.00"), D("0"), D("1180.00"))


def test_every_company_has_the_gst_accounts(client, shop):
    tb = {r["code"]: (r["name"], r["type"]) for r in client.get("/reports/trial-balance", headers=shop["h"]).json()["accounts"]}
    assert {c: tb[c] for c in ("1401", "1402", "1403", "2101", "2102", "2103")} == {
        "1401": ("Input CGST", "asset"), "1402": ("Input SGST/UTGST", "asset"), "1403": ("Input IGST", "asset"),
        "2101": ("Output CGST", "liability"), "2102": ("Output SGST/UTGST", "liability"), "2103": ("Output IGST", "liability")}
