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


# ---------------------------------------------------------------- one shipment at a time, cancel the rest (roadmap 1.5)
def shipments_of(client, w, so_id):
    return client.get(f"/sales-orders/{so_id}/shipments", headers=w["h"]).json()


def invoice_shipment(client, w, so_id, shipment_id, h=None, key=None, **body):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/sales-orders/{so_id}/shipments/{shipment_id}/invoice", headers=headers, json=body or None)


def get_order(client, w, so_id):
    return client.get(f"/sales-orders/{so_id}", headers=w["h"]).json()


def pay(client, w, so_id, amount, h=None):
    return client.post(f"/sales-orders/{so_id}/payments", headers=h or w["h"], json={"amount": amount})


def stock_of(client, w, sku) -> tuple[D, D]:
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == sku)
    return D(row["qty"]), D(row["reserved"])


def test_a_shipment_is_invoiced_by_itself_and_the_order_follows(client, shop):
    """Inter-state (IGST): 1 chip and both widgets shipped and invoiced while 2 chips wait; the order stays partially
    shipped, owes what is invoiced, and is invoiced once the last shipment is."""
    w = shop
    so = order(client, w, "ka", [("CHIPS", "3"), ("WIDGET", "2")])
    first = ship(client, w, so, {"CHIPS": "1", "WIDGET": "2"})
    r = invoice_shipment(client, w, so["id"], first["id"])
    assert r.status_code == 201, r.text
    inv = r.json()
    assert re.fullmatch(r"INV-\d\d-\d\d-000001", inv["number"])
    assert [(l["description"], l["qty"], l["taxable_value"], l["igst"]) for l in inv["lines"]] == [
        ("Potato chips", "1.0000", "33.33", "1.67"), ("Widget", "2.0000", "66.66", "12.00")]
    assert (inv["total"], inv["order"]["status"]) == ("113.66", "partially_shipped")
    now = get_order(client, w, so["id"])
    assert (now["status"], now["ordered_total"], now["invoiced_total"], now["total"], now["due"]) == (
        "partially_shipped", "183.65", "113.66", "113.66", "113.66")
    assert {l["item_id"]: (l["invoiced_qty"], l["to_ship"]) for l in now["lines"]} == {
        w["CHIPS"]: ("1.0000", "2.0000"), w["WIDGET"]: ("2.0000", "0.0000")}
    assert [(s["id"], s["invoice_id"], s["invoice_number"]) for s in shipments_of(client, w, so["id"])] == [
        (first["id"], inv["id"], inv["number"])]
    second = ship(client, w, so, {"CHIPS": "2"})
    assert (second["invoice_id"], second["invoice_number"]) == (None, None)
    r = invoice_shipment(client, w, so["id"], second["id"])
    assert r.status_code == 201, r.text
    last = r.json()
    assert [(l["taxable_value"], l["igst"]) for l in last["lines"]] == [("66.66", "3.33")]   # the rest of 99.99, 5.00
    now = get_order(client, w, so["id"])
    assert (now["status"], now["invoiced_total"], now["total"], now["ordered_total"]) == (
        "invoiced", "183.65", "183.65", "183.65")
    for i in (inv, last):
        assert entry_total(client, w, i["number"]) == D(i["total"])


@pytest.mark.parametrize("parts, expected", [
    (["1", "1", "1"], [("33.33", "0.83"), ("33.33", "0.83"), ("33.33", "0.84")]),
    (["4", "6"], [("133.32", "3.33"), ("199.98", "5.00")])])
def test_the_invoice_that_completes_a_line_takes_the_rest_of_its_tax(client, shop, parts, expected):
    w = shop
    so = order(client, w, "mh", [("CHIPS", str(sum(int(p) for p in parts)))])
    made = []
    for qty in parts:
        s = ship(client, w, so, {"CHIPS": qty})
        r = invoice_shipment(client, w, so["id"], s["id"])
        assert r.status_code == 201, r.text
        made.append(r.json())
    assert [(i["lines"][0]["taxable_value"], i["lines"][0]["cgst"]) for i in made] == expected
    assert all(i["lines"][0]["cgst"] == i["lines"][0]["sgst"] for i in made)
    [line] = get_order(client, w, so["id"])["lines"]
    assert sum((D(i["lines"][0]["cgst"]) for i in made), D("0")) == D(line["cgst"])
    assert sum((D(i["net_total"]) for i in made), D("0")) == D(line["taxable_value"])
    assert get_order(client, w, so["id"])["status"] == "invoiced"


def cancels(client, w) -> list[dict]:
    return [a for a in client.get("/reports/audit", headers=w["h"], params={"limit": 500}).json()
            if a["entity"] == "sales_order" and a["action"] == "cancel"]


REASON = {"reason": "the customer needs no more"}


def test_cancelling_a_partially_shipped_order_cancels_its_unshipped_rest(client, shop):
    """4 widgets at 10, 1 shipped and invoiced: cancel takes the 3 left, releases their reservation, prices the order
    for what it ships (10.00 + 0.90 + 0.90) and audits it as the unshipped rest; the order is invoiced, then paid."""
    w = shop
    so = order(client, w, "mh", [("WIDGET", "4")], price="10")
    s = ship(client, w, so, {"WIDGET": "1"})
    assert invoice_shipment(client, w, so["id"], s["id"]).status_code == 201
    assert stock_of(client, w, "WIDGET") == (D("49"), D("3"))
    r = client.post(f"/sales-orders/{so['id']}/cancel", headers=w["h"], json=REASON)
    assert r.status_code == 200, r.text
    now = r.json()
    assert (now["status"], now["net_total"], now["tax_total"], now["total"], now["due"]) == (
        "invoiced", "10.00", "1.80", "11.80", "11.80")
    [line] = now["lines"]
    assert (line["qty"], line["cancelled_qty"], line["shipped_qty"], line["to_ship"], line["cgst"]) == (
        "4.0000", "3.0000", "1.0000", "0.0000", "0.90")
    assert stock_of(client, w, "WIDGET") == (D("49"), D("0"))
    assert [a["detail"] for a in cancels(client, w)] == [{
        "reason": REASON["reason"], "scope": "unshipped rest", "lines": [{"line_id": line["id"], "cancelled_qty": "3.0000"}],
        "before": {"net": "40.00", "tax": "7.20"}, "after": {"net": "10.00", "tax": "1.80"}}]
    r = client.post(f"/sales-orders/{so['id']}/cancel", headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json()["error"] == "Cannot cancel an order in status invoiced"
    assert pay(client, w, so["id"], "11.80").json()["status"] == "paid"


@pytest.mark.parametrize("invoiced_first, expected", [(True, ("0.83", "0.83")), (False, ("0.83", "0.84"))])
def test_after_a_cancelled_rest_the_orders_invoices_add_up_to_it(client, shop, invoiced_first, expected):
    """3 chips at 33.33, 1 + 1 shipped, the third cancelled. Both shipments invoiced first: the order's tax becomes what
    they took (0.83 + 0.83 a side, not 1.67 for 2 chips taxed at once). The second invoiced after the cancel: it
    completes the line at 2 chips and takes the rest (0.84). Either way the invoices equal the order."""
    w = shop
    so = order(client, w, "mh", [("CHIPS", "3")])
    first, second = ship(client, w, so, {"CHIPS": "1"}), ship(client, w, so, {"CHIPS": "1"})
    assert invoice_shipment(client, w, so["id"], first["id"]).status_code == 201
    if invoiced_first:
        assert invoice_shipment(client, w, so["id"], second["id"]).status_code == 201
    r = client.post(f"/sales-orders/{so['id']}/cancel", headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == ("invoiced" if invoiced_first else "shipped"), r.text
    if not invoiced_first:
        r = client.post(f"/sales-orders/{so['id']}/invoice", headers=w["h"])
        assert r.status_code == 200 and r.json()["status"] == "invoiced", r.text
    made = invoices(client, w, so["id"])
    assert tuple(i["lines"][0]["cgst"] for i in made) == expected
    now = get_order(client, w, so["id"])
    assert sum((D(i["total"]) for i in made), D("0")) == D(now["total"]) == D(now["net_total"]) + D(now["tax_total"])
    assert now["lines"][0]["cgst"] == str(sum((D(c) for c in expected), D("0")))
    assert pay(client, w, so["id"], now["due"]).json()["status"] == "paid"


def test_payments_take_what_the_invoices_leave_due(client, shop):
    w = shop
    so = order(client, w, "mh", [("WIDGET", "4")], price="10")
    first = ship(client, w, so, {"WIDGET": "1"})
    r = pay(client, w, so["id"], "1")
    assert r.status_code == 409 and r.json()["error"] == "Only invoiced orders can be paid"
    assert get_order(client, w, so["id"])["payable"] == "0.00"                     # nothing invoiced yet
    assert invoice_shipment(client, w, so["id"], first["id"]).json()["order"]["payable"] == "11.80"
    r = pay(client, w, so["id"], "11.81")
    assert r.status_code == 409 and r.json() == {"error": "Payment must be positive and not exceed the amount due",
                                                 "detail": {"due": "11.80"}}
    r = pay(client, w, so["id"], "11.80")
    assert r.status_code == 200 and (r.json()["status"], r.json()["due"], r.json()["payable"]) == (
        "partially_shipped", "0.00", "0.00"), r.text
    assert pay(client, w, so["id"], "0.01").status_code == 409                       # nothing due until the next invoice
    rest = ship(client, w, so, {"WIDGET": "3"})
    after = invoice_shipment(client, w, so["id"], rest["id"]).json()["order"]
    assert (after["status"], after["payable"]) == ("invoiced", "35.40")
    paid = pay(client, w, so["id"], "35.40").json()
    assert (paid["status"], paid["payable"]) == ("paid", "0.00")
    [p, _] = client.get(f"/sales-orders/{so['id']}/payments", headers=w["h"]).json()
    r = client.post(f"/sales-orders/{so['id']}/payments/{p['id']}/reverse", headers=w["h"], json={"reason": "bounced"})
    assert r.status_code == 200 and (r.json()["status"], r.json()["due"]) == ("invoiced", "11.80"), r.text


def test_a_shipment_is_invoiced_once_and_only_while_posted(client, shop):
    w = shop
    so = order(client, w, "mh", [("WIDGET", "4")], price="10")
    first, second = ship(client, w, so, {"WIDGET": "1"}), ship(client, w, so, {"WIDGET": "1"})
    a, b = (invoice_shipment(client, w, so["id"], first["id"], key="inv-1") for _ in range(2))
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    r = invoice_shipment(client, w, so["id"], first["id"], key="inv-2")
    assert r.status_code == 409 and r.json() == {"error": "This shipment is already invoiced",
                                                 "detail": {"invoice_id": a.json()["id"], "number": a.json()["number"]}}
    r = invoice_shipment(client, w, so["id"], second["id"], posting_date="2099-01-01")
    assert r.status_code == 422                                                    # in the future
    assert client.post(f"/sales-orders/{so['id']}/shipments/{second['id']}/reverse", headers=w["h"],
                       json={"reason": "posted by mistake"}).status_code == 200
    r = invoice_shipment(client, w, so["id"], second["id"])
    assert r.status_code == 409 and r.json()["error"] == "This shipment is reversed"
    other = order(client, w, "mh", [("WIDGET", "1")], price="10")
    theirs = ship(client, w, other, {"WIDGET": "1"})
    r = invoice_shipment(client, w, so["id"], theirs["id"])                         # another order's shipment
    assert r.status_code == 404 and r.json()["error"] == "Shipment not found"
    assert invoice_shipment(client, w, so["id"], second["id"], h=user(client, w, "stores@acme.com", "warehouse")).status_code == 403
    stranger = signup(client, "Other Co", "boss@other.com")
    r = invoice_shipment(client, w, other["id"], theirs["id"], h=stranger)
    assert r.status_code == 404
    assert [i["number"] for i in invoices(client, w, so["id"])] == [a.json()["number"]]
    assert invoices(client, w, other["id"]) == []


def test_an_invoiced_shipment_is_not_reversed_but_an_uninvoiced_one_is(client, shop):
    from tests.conftest import assert_shipments_match_postings
    w = shop
    so = order(client, w, "mh", [("WIDGET", "4")], price="10")
    first, second = ship(client, w, so, {"WIDGET": "1"}), ship(client, w, so, {"WIDGET": "1"})
    assert invoice_shipment(client, w, so["id"], first["id"]).status_code == 201
    reverse = lambda path: client.post(f"/sales-orders/{so['id']}/{path}", headers=w["h"], json={"reason": "wrong"})
    r = reverse(f"shipments/{first['id']}/reverse")
    assert r.status_code == 409 and r.json()["error"] == "This shipment is invoiced: it needs a credit note (roadmap 1.7)"
    r = reverse(f"shipments/{second['id']}/reverse")
    assert r.status_code == 200 and r.json()["status"] == "partially_shipped", r.text
    r = reverse("shipment/reverse")                          # the old call: its one posted shipment is invoiced
    assert r.status_code == 409 and r.json()["error"] == "This shipment is invoiced: it needs a credit note (roadmap 1.7)"
    assert [s["status"] for s in shipments_of(client, w, so["id"])] == ["posted", "reversed"]
    assert_shipments_match_postings()


def test_receivables_follow_each_orders_invoices(client, shop, books_at):
    """One order (15 days' terms) invoiced in two parts: listed while partially shipped, at what is invoiced; its due
    date is that of the oldest invoice payments have not covered."""
    w = shop
    books_at("2027-01-05T06:30:00+00:00")
    so = order(client, w, "mh", [("WIDGET", "4")], price="10")
    s = ship(client, w, so, {"WIDGET": "1"})
    assert invoice_shipment(client, w, so["id"], s["id"]).status_code == 201          # 11.80, due 20 January
    books_at("2027-01-10T06:30:00+00:00")
    report = client.get("/reports/receivables", headers=w["h"]).json()
    assert [(l["so_id"], l["invoice_date"], l["due_date"], l["total"], l["open"]) for l in report["lines"]] == [
        (so["id"], "2027-01-05", "2027-01-20", "11.80", "11.80")]
    s = ship(client, w, so, {"WIDGET": "3"})
    assert invoice_shipment(client, w, so["id"], s["id"]).status_code == 201          # 35.40, due 25 January
    books_at("2027-01-22T06:30:00+00:00")
    line = lambda: client.get("/reports/receivables", headers=w["h"]).json()["lines"][0]
    assert (line()["due_date"], line()["days_overdue"], line()["total"], line()["open"]) == ("2027-01-20", 2, "47.20", "47.20")
    assert pay(client, w, so["id"], "11.80").status_code == 200                       # the first invoice is covered
    assert (line()["invoice_date"], line()["due_date"], line()["days_overdue"], line()["open"]) == (
        "2027-01-05", "2027-01-25", 0, "35.40")
    report = client.get("/reports/receivables", headers=w["h"]).json()
    assert report["total"] == report["account_balance"] == "35.40"
