"""Sales invoices as documents (roadmap 1.5): one tax invoice per shipment, numbered INV-26-27-000001 per company and
financial year with no gaps (16 characters, rule 46), its lines exactly the shipment's quantities taxed as their order
line was (the invoice that completes a line takes the rest, so a line's invoices add up to its frozen tax), posted by
its own entry whose total it equals, the seller and the buyer frozen, and never changed once made."""
import re
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import gstin, signup, user

KA = gstin("29")


@pytest.fixture
def shop(client):
    """A Maharashtra company with items at 5 and 18 %, 50 of each in stock, a customer in its state (15 days' terms)
    and one in Karnataka."""
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "CHIPS": mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5", "hsn_code": "20052000"}),
         "WIDGET": mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"}),
         "mh": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27", "payment_terms_days": 15,
                                "address": "Shop 4, Linking Road, Mumbai"}),
         "ka": mk("/partners", {"kind": "customer", "name": "Bengaluru Foods", "gstin": KA})}
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w[s], "qty": "50", "unit_price": "10"} for s in ("CHIPS", "WIDGET")]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": w["wh"], "lines": [
        {"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]}).status_code == 200
    assert client.patch("/company/settings", headers=h, json={"address": "Plot 12, MIDC, Pune"}).status_code == 200
    return w


def order(client, w, customer, lines, price="33.33"):
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w[s], "qty": q, "unit_price": price} for s, q in lines]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    return so


def ship(client, w, so, qtys: dict):
    line = {l["item_id"]: l["id"] for l in so["lines"]}
    r = client.post(f"/sales-orders/{so['id']}/shipments", headers=w["h"], json={
        "lines": [{"line_id": line[w[s]], "qty": q} for s, q in qtys.items()]})
    assert r.status_code == 201, r.text
    return r.json()


def invoices(client, w, so_id):
    return client.get(f"/sales-orders/{so_id}/invoices", headers=w["h"]).json()


def entry_total(client, w, entry_number: str) -> D:
    """The 1100 debit of the INVOICE entry whose memo names this invoice number."""
    entries = client.get("/reports/journals", headers=w["h"], params={"ref_type": "INVOICE", "limit": 200}).json()
    [e] = [e for e in entries if entry_number in e["memo"]]
    return sum((D(l["debit"]) for l in e["lines"] if l["account"] == "1100"), D("0"))


def test_invoicing_a_shipped_order_makes_one_numbered_invoice_per_shipment(client, shop):
    """3 chips at 33.33 and 2 widgets, shipped 1 chip first, then the rest: two invoices. The first taxes its one chip
    on its own (0.83 + 0.83); the second completes the chips line and takes the rest of its frozen tax (1.67 + 1.67),
    so the line's invoices add up to the order line's 99.99 and 2.50 + 2.50."""
    w = shop
    so = order(client, w, "mh", [("CHIPS", "3"), ("WIDGET", "2")])
    ship(client, w, so, {"CHIPS": "1"})
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{so['id']}/invoice", headers=w["h"])
    assert r.status_code == 200 and r.json()["status"] == "invoiced", r.text
    first, second = invoices(client, w, so["id"])
    assert re.fullmatch(r"INV-\d\d-\d\d-000001", first["number"]) and len(first["number"]) == 16
    assert second["number"] == first["number"][:-1] + "2"
    assert [(l["description"], l["qty"], l["taxable_value"], l["cgst"], l["sgst"], l["igst"]) for l in first["lines"]] == [
        ("Potato chips", "1.0000", "33.33", "0.83", "0.83", "0.00")]
    assert [(l["description"], l["qty"], l["taxable_value"], l["cgst"], l["sgst"]) for l in second["lines"]] == [
        ("Potato chips", "2.0000", "66.66", "1.67", "1.67"), ("Widget", "2.0000", "66.66", "6.00", "6.00")]
    order_now = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    chips = next(l for l in order_now["lines"] if l["item_id"] == w["CHIPS"])
    assert (D(first["lines"][0]["cgst"]) + D(second["lines"][0]["cgst"]), chips["cgst"]) == (D("2.50"), "2.50")
    assert D(first["total"]) + D(second["total"]) == D(order_now["total"])
    for inv in (first, second):                                     # every invoice equals its own entry
        assert entry_total(client, w, inv["number"]) == D(inv["total"])
        assert (inv["tax_mode"], inv["supply"], inv["place_of_supply"], inv["b2b"]) == ("line", "intra", "27", False)
    assert (first["seller"], first["buyer"]) == (
        {"name": "Acme Mfg", "address": "Plot 12, MIDC, Pune", "gstin": "27AAPFU0939F1ZV", "state": "27"},
        {"name": "Mumbai Mart", "address": "Shop 4, Linking Road, Mumbai", "gstin": None, "state": "27"})
    from datetime import date, timedelta
    assert date.fromisoformat(first["due_date"]) == date.fromisoformat(first["invoice_date"]) + timedelta(days=15)


def test_an_invoice_keeps_the_seller_and_buyer_as_they_were(client, shop):
    w = shop
    so = order(client, w, "ka", [("WIDGET", "1")], price="100")
    for step in ("ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    [inv] = invoices(client, w, so["id"])
    assert (inv["supply"], inv["igst_total"], inv["b2b"], inv["buyer"]["gstin"]) == ("inter", "18.00", True, KA)
    assert client.patch("/company/settings", headers=w["h"], json={"address": "New office"}).status_code == 200
    assert client.patch(f"/partners/{w['ka']}", headers=w["h"], json={"address": "Moved", "name": "BF Ltd"}).status_code == 200
    again = client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()
    assert (again["seller"]["address"], again["buyer"]["name"], again["buyer"]["address"]) == ("Plot 12, MIDC, Pune",
                                                                                              "Bengaluru Foods", None)


def test_numbers_have_no_gaps_per_company_and_financial_year(client, shop, books_at):
    """A refused invoice takes no number; another company starts its own series; April starts a new year's."""
    w = shop
    books_at("2027-03-31T06:00:00+00:00")
    a, b, c = (order(client, w, "mh", [("WIDGET", "1")], price="10") for _ in range(3))
    for so in (a, b, c):
        assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{a['id']}/invoice", headers=w["h"], json={"posting_date": "2027-04-01"})
    assert r.status_code == 422                                     # in the future: refused, no number taken
    assert client.post(f"/sales-orders/{a['id']}/invoice", headers=w["h"]).status_code == 200
    books_at("2027-04-01T06:00:00+00:00")
    assert client.post(f"/sales-orders/{b['id']}/invoice", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{c['id']}/invoice", headers=w["h"]).status_code == 200
    numbers = [invoices(client, w, so["id"])[0]["number"] for so in (a, b, c)]
    assert numbers == ["INV-26-27-000001", "INV-27-28-000001", "INV-27-28-000002"]
    other = signup(client, "Other Co", "boss@other.com")
    mk = lambda path, body: client.post(path, headers=other, json=body).json()["id"]
    o = {"h": other, "WIDGET": mk("/items", {"sku": "W", "name": "W", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "M", "name": "M"}), "vendor": mk("/partners", {"kind": "vendor", "name": "V", "state_code": "27"}),
         "mh": mk("/partners", {"kind": "customer", "name": "C", "state_code": "27"})}
    po = client.post("/purchase-orders", headers=other, json={"vendor_id": o["vendor"], "lines": [{"item_id": o["WIDGET"], "qty": "1", "unit_price": "1"}]}).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=other)
    client.post(f"/purchase-orders/{po['id']}/receive", headers=other, json={"warehouse_id": o["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": "1"}]})
    so = order(client, o, "mh", [("WIDGET", "1")], price="10")
    for step in ("ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=other).status_code == 200
    assert invoices(client, o, so["id"])[0]["number"] == "INV-27-28-000001"


def test_invoicing_twice_is_idempotent(client, shop):
    w = shop
    so = order(client, w, "mh", [("WIDGET", "1")], price="10")
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    h = {**w["h"], "Idempotency-Key": "invoice-1"}
    first, again = (client.post(f"/sales-orders/{so['id']}/invoice", headers=h) for _ in range(2))
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    r = client.post(f"/sales-orders/{so['id']}/invoice", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == "Order is invoiced, expected shipped"
    assert len(invoices(client, w, so["id"])) == 1


def owner(statement: str, **params):
    from app.core.db import engine
    with engine.begin() as c:
        return c.execute(sa.text(statement), params)


def test_an_invoice_is_never_changed_and_never_bills_more_than_shipped_even_for_the_owner(client, shop):
    from tests.conftest import ON_PG
    if not ON_PG:
        pytest.skip("database triggers: PostgreSQL only")
    w = shop
    so = order(client, w, "mh", [("WIDGET", "2")], price="10")
    for step in ("ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    [inv] = invoices(client, w, so["id"])
    for statement in ("UPDATE invoices SET total = 0 WHERE id = :i", "DELETE FROM invoices WHERE id = :i",
                      "UPDATE invoice_lines SET qty = 1 WHERE invoice_id = :i", "DELETE FROM invoice_lines WHERE invoice_id = :i"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            owner(statement, i=inv["id"])
    line = inv["lines"][0]
    insert = ("INSERT INTO invoice_lines (tenant_id, invoice_id, so_line_id, shipment_line_id, item_id, description, uom, "
              "qty, unit_price, taxable_value, tax) SELECT tenant_id, invoice_id, so_line_id, :sl, item_id, description, uom, "
              ":q, unit_price, 0, 0 FROM invoice_lines WHERE id = :l")
    with pytest.raises(sa.exc.IntegrityError, match="uq_invoice_lines_shipment_line_id"):
        owner(insert, sl=line["shipment_line_id"], q=line["qty"], l=line["id"])         # the same shipped qty twice
    with pytest.raises(sa.exc.DBAPIError, match="is invoiced: it is not reversed"):
        owner("UPDATE shipments SET status = 'reversed' WHERE so_id = :s", s=so["id"])


def test_the_database_bills_only_posted_shipped_quantities(client, shop):
    """The trigger: an invoice line's quantity is its shipment line's, the shipment is posted and of the same order."""
    from tests.conftest import ON_PG
    if not ON_PG:
        pytest.skip("database triggers: PostgreSQL only")
    w = shop
    so = order(client, w, "mh", [("WIDGET", "2")], price="10")
    for step in ("ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    other = order(client, w, "mh", [("WIDGET", "3")], price="10")
    assert client.post(f"/sales-orders/{other['id']}/ship", headers=w["h"]).status_code == 200
    [shipped] = client.get(f"/sales-orders/{other['id']}/shipments", headers=w["h"]).json()
    [inv] = invoices(client, w, so["id"])
    line = inv["lines"][0]
    insert = ("INSERT INTO invoice_lines (tenant_id, invoice_id, so_line_id, shipment_line_id, item_id, description, uom, "
              "qty, unit_price, taxable_value, tax) SELECT tenant_id, invoice_id, :sol, :sl, item_id, description, uom, "
              ":q, unit_price, 0, 0 FROM invoice_lines WHERE id = :l")
    for sol, q in ((shipped["lines"][0]["so_line_id"], "3"), (line["so_line_id"], "3")):   # another order's shipment
        with pytest.raises(sa.exc.DBAPIError, match="must bill exactly its posted quantity"):
            owner(insert, sol=sol, sl=shipped["lines"][0]["id"], q=q, l=line["id"])


def test_invoices_are_read_by_sales_of_their_own_company(client, shop):
    w = shop
    so = order(client, w, "mh", [("WIDGET", "1")], price="10")
    for step in ("ship", "invoice"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    [inv] = invoices(client, w, so["id"])
    listed = client.get("/invoices", headers=w["h"]).json()
    assert [(i["id"], i["so_number"]) for i in listed] == [(inv["id"], so["number"])]
    assert client.get("/invoices", headers=w["h"], params={"customer_id": w["ka"]}).json() == []
    assert client.get("/invoices", headers=w["h"], params={"from": "2099-01-01", "to": "2099-01-31"}).json() == []
    seller = user(client, w, "sales@acme.com", "sales")
    assert client.get(f"/invoices/{inv['id']}", headers=seller).status_code == 200
    assert client.get(f"/invoices/{inv['id']}", headers=user(client, w, "stores@acme.com", "warehouse")).status_code == 403
    other = signup(client, "Other Co", "boss@other.com")
    r = client.get(f"/invoices/{inv['id']}", headers=other)
    assert r.status_code == 404 and r.json()["error"] == "Invoice not found"
    assert client.get("/invoices", headers=other).json() == []
    for method in ("patch", "put", "delete"):
        assert getattr(client, method)(f"/invoices/{inv['id']}", headers=w["h"]).status_code == 405


def test_an_order_invoiced_with_nothing_due_is_paid(client, shop):
    """R25: an admin's order at price 0 is invoiced at 0 (numbered, its entry without lines) and paid at once."""
    w = shop
    so = order(client, w, "mh", [("WIDGET", "1")], price="0")
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    balances = lambda: {a["code"]: a["balance"] for a in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]}
    before = balances()
    r = client.post(f"/sales-orders/{so['id']}/invoice", headers=w["h"])
    assert r.status_code == 200 and (r.json()["status"], r.json()["due"]) == ("paid", "0.00"), r.text
    [inv] = invoices(client, w, so["id"])
    assert (inv["total"], inv["number"][-6:]) == ("0.00", "000001")
    assert balances() == before                                                     # the zero invoice moves nothing
    assert client.get("/reports/receivables", headers=w["h"]).json()["lines"] == []
    assert client.get("/sales-orders", headers=w["h"], params={"status": "paid"}).json()[0]["id"] == so["id"]


def test_an_order_from_before_per_line_gst_is_invoiced_at_its_flat_tax(client, shop):
    w = shop
    so = order(client, w, "mh", [("WIDGET", "3")], price="33.33")
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=w["h"]).status_code == 200
    owner("UPDATE so_lines SET hsn_code = NULL, gst_rate = NULL, taxable_value = NULL, cgst = NULL, sgst = NULL, "
          "igst = NULL WHERE so_id = :s", s=so["id"])
    owner("UPDATE sales_orders SET tax_mode = 'flat', place_of_supply = NULL, supply = NULL, customer_gstin = NULL, "
          "net_total = 99.99, tax_total = 18.00 WHERE id = :s", s=so["id"])
    assert client.post(f"/sales-orders/{so['id']}/invoice", headers=w["h"]).status_code == 200
    [inv] = invoices(client, w, so["id"])
    assert (inv["tax_mode"], inv["net_total"], inv["tax_total"], inv["cgst_total"], inv["total"]) == \
        ("flat", "99.99", "18.00", "0.00", "117.99")
    assert (inv["lines"][0]["gst_rate"], inv["lines"][0]["cgst"], inv["lines"][0]["tax"]) == (None, None, "18.00")
    assert entry_total(client, w, inv["number"]) == D("117.99")
