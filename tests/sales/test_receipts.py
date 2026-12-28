"""Customer receipts (roadmap 1.6): money from a customer, numbered RC-26-27-000001 per company and financial year,
applied to their invoices by allocations (never more than an invoice leaves open, nor than the receipt), oldest first
when none are listed; what no invoice takes is the customer's advance (2300 Customer Advances). Each order's paid and
status follow what is allocated to its invoices; 1100 is always the open invoices and 2300 the unallocated receipts
(assert_receipts_reconcile). The order page's payment is a receipt of the order's customer."""
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, assert_receipts_reconcile, posting_counts, signup, user

REASON = {"reason": "the cheque bounced"}


@pytest.fixture
def books(client):
    """A Maharashtra company with 50 widgets (18 %) in stock, two customers in its state (Mumbai Mart, 15 days' terms;
    Pune Stores, 30), a supplier and an accountant."""
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "WIDGET": mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"}),
         "mh": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27", "payment_terms_days": 15}),
         "pune": mk("/partners", {"kind": "customer", "name": "Pune Stores", "state_code": "27", "payment_terms_days": 30})}
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["WIDGET"], "qty": "50", "unit_price": "10"}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": w["wh"], "lines": [
        {"line_id": po["lines"][0]["id"], "qty": "50"}]}).status_code == 200
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    return w


def invoiced(client, w, customer="mh", shipments=1, price="100") -> tuple[dict, list[dict]]:
    """An order of one widget per shipment at price, each shipped and invoiced by itself (118.00 an invoice at 100)."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"], "lines": [
        {"item_id": w["WIDGET"], "qty": str(shipments), "unit_price": price}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    out = []
    for _ in range(shipments):
        s = client.post(f"/sales-orders/{so['id']}/shipments", headers=w["h"], json={
            "lines": [{"line_id": so["lines"][0]["id"], "qty": "1"}]})
        assert s.status_code == 201, s.text
        i = client.post(f"/sales-orders/{so['id']}/shipments/{s.json()['id']}/invoice", headers=w["h"])
        assert i.status_code == 201, i.text
        out.append(i.json())
    return so, out


def receive(client, w, h=None, key=None, **body):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post("/receipts", headers=headers, json={"method": "bank", **body})


def ok(r, status=201) -> dict:
    assert r.status_code == status, r.text
    return r.json()


def refused(r, status, error) -> dict | None:
    assert (r.status_code, r.json().get("error")) == (status, error), r.text
    return r.json().get("detail")


def balances(client, w) -> dict[str, D]:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]
    return {a["code"]: D(a["balance"]) for a in tb}


def order_of(client, w, so) -> dict:
    return client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()


def receipt_entries(client, w) -> list[dict]:
    return client.get("/reports/journals", headers=w["h"], params={"ref_type": "RECEIPT", "limit": 200}).json()


def lines_of(entry) -> list[tuple[str, str, str]]:
    return sorted((l["account"], l["debit"], l["credit"]) for l in entry["lines"])


def test_a_receipt_pays_invoices_of_several_orders_and_each_order_follows(client, books):
    w = books
    first, (i1, i2) = invoiced(client, w, shipments=2)
    second, (i3,) = invoiced(client, w)
    r = ok(receive(client, w, customer_id=w["mh"], amount="250", reference="UTR 4471", allocations=[
        {"invoice_id": i1["id"], "amount": "118"}, {"invoice_id": i2["id"], "amount": "14"},
        {"invoice_id": i3["id"], "amount": "118"}]))
    assert re.fullmatch(r"RC-\d\d-\d\d-000001", r["number"])
    assert (r["amount"], r["allocated"], r["unallocated"], r["method"], r["reference"], r["status"]) == (
        "250.00", "250.00", "0.00", "bank", "UTR 4471", "posted")
    assert [(a["invoice_number"], a["so_id"], a["amount"], a["kind"], a["standing"]) for a in r["allocations"]] == [
        (i1["number"], first["id"], "118.00", "allocation", True), (i2["number"], first["id"], "14.00", "allocation", True),
        (i3["number"], second["id"], "118.00", "allocation", True)]
    one, two = order_of(client, w, first), order_of(client, w, second)
    assert (one["status"], one["paid"], one["payable"]) == ("invoiced", "132.00", "104.00")   # 236 invoiced
    assert (two["status"], two["paid"], two["payable"]) == ("paid", "118.00", "0.00")
    [entry] = receipt_entries(client, w)
    assert lines_of(entry) == [("1000", "250.00", "0.00"), ("1100", "0.00", "250.00")]
    assert client.get(f"/receipts/{r['id']}", headers=w["h"]).json() == r
    [a] = [a for a in client.get("/reports/audit", headers=w["h"]).json() if a["entity"] == "customer_receipt"]
    assert (a["action"], a["detail"]["number"], a["detail"]["advance"]) == ("create", r["number"], "0.00")
    assert_receipts_reconcile()


def test_without_allocations_a_receipt_pays_the_oldest_invoices_first_and_the_rest_is_an_advance(client, books):
    w = books
    first, (i1,) = invoiced(client, w)
    second, (i2,) = invoiced(client, w)
    elsewhere, _ = invoiced(client, w, customer="pune")
    before = balances(client, w)
    r = ok(receive(client, w, customer_id=w["mh"], amount="300", method="upi"))
    assert [(a["invoice_id"], a["amount"]) for a in r["allocations"]] == [(i1["id"], "118.00"), (i2["id"], "118.00")]
    assert (r["allocated"], r["unallocated"]) == ("236.00", "64.00")
    assert {order_of(client, w, so)["status"] for so in (first, second)} == {"paid"}
    assert order_of(client, w, elsewhere)["paid"] == "0.00"                    # another customer's invoice: untouched
    [entry] = receipt_entries(client, w)
    assert lines_of(entry) == [("1000", "300.00", "0.00"), ("1100", "0.00", "236.00"), ("2300", "0.00", "64.00")]
    after = balances(client, w)
    assert (after["1000"] - before["1000"], after["1100"] - before["1100"], after["2300"]) == (300, -236, -64)
    kept = ok(receive(client, w, customer_id=w["mh"], amount="50", method="cash", allocations=[]))
    assert (kept["allocated"], kept["unallocated"], kept["allocations"]) == ("0.00", "50.00", [])
    assert balances(client, w)["2300"] == -114
    assert_receipts_reconcile()


def test_allocations_never_exceed_an_invoice_balance_nor_the_receipt(client, books):
    w = books
    _, (mine,) = invoiced(client, w)
    _, (theirs,) = invoiced(client, w, customer="pune")
    outsider = signup(client, "Other Co", "boss@other.com")
    stranger = client.post("/partners", headers=outsider, json={"kind": "customer", "name": "Their Buyer",
                                                                "state_code": "27"}).json()["id"]
    counts = posting_counts()
    one = lambda amount, invoice=mine["id"]: [{"invoice_id": invoice, "amount": amount}]
    assert refused(receive(client, w, customer_id=w["mh"], amount="200", allocations=one("118.01")), 409,
                   "Allocation exceeds the invoice's balance") == {"invoice_id": mine["id"], "number": mine["number"],
                                                                    "balance": "118.00"}
    refused(receive(client, w, customer_id=w["mh"], amount="100", allocations=one("118")), 422,
            "The allocations come to more than the receipt")
    refused(receive(client, w, customer_id=w["mh"], amount="100", allocations=one("10") + one("10")), 422,
            "An invoice is listed twice")
    refused(receive(client, w, customer_id=w["mh"], amount="100", allocations=one("10", theirs["id"])), 404,
            "Invoice not found")                                           # another customer's
    refused(receive(client, w, h=outsider, customer_id=stranger, amount="100", allocations=one("10")), 404,
            "Invoice not found")                                           # another company's
    for customer in (w["vendor"], stranger, 10 ** 9):
        refused(receive(client, w, customer_id=customer, amount="100"), 404, "Customer not found")
    for bad in ({"amount": "0"}, {"amount": "-1"}, {"amount": "1.001"}, {"method": "barter"}):
        assert receive(client, w, **{"customer_id": w["mh"], "amount": "10", **bad}).status_code == 422
    assert posting_counts() == counts                                      # nothing was posted
    ok(receive(client, w, customer_id=w["mh"], amount="100", allocations=one("100")))
    assert refused(receive(client, w, customer_id=w["mh"], amount="100", allocations=one("18.01")), 409,
                   "Allocation exceeds the invoice's balance")["balance"] == "18.00"
    ok(receive(client, w, customer_id=w["mh"], amount="18", allocations=one("18")))
    assert_receipts_reconcile()


def test_a_receipt_is_dated_on_or_after_what_it_pays_and_never_in_the_future(client, books, books_at):
    w = books
    books_at("2027-01-10T06:30:00+00:00")
    so, (inv,) = invoiced(client, w)
    books_at("2027-01-20T06:30:00+00:00")
    assert refused(receive(client, w, customer_id=w["mh"], amount="10", receipt_date="2027-01-09", allocations=[
        {"invoice_id": inv["id"], "amount": "10"}]), 409, "This receipt is dated before an invoice it pays") == {
        "invoice_id": inv["id"], "number": inv["number"], "invoice_date": "2027-01-10"}
    refused(receive(client, w, customer_id=w["mh"], amount="10", receipt_date="2027-01-21"), 422,
            "Posting date cannot be in the future")
    early = ok(receive(client, w, customer_id=w["mh"], amount="10", receipt_date="2027-01-09"))
    assert (early["receipt_date"], early["allocations"], early["unallocated"]) == ("2027-01-09", [], "10.00")
    paid = ok(receive(client, w, customer_id=w["mh"], amount="118", receipt_date="2027-01-15"))
    assert [(a["invoice_id"], a["allocation_date"]) for a in paid["allocations"]] == [(inv["id"], "2027-01-15")]
    assert order_of(client, w, so)["status"] == "paid"
    assert_receipts_reconcile()


def test_receipts_are_idempotent(client, books):
    w = books
    invoiced(client, w)
    first = ok(receive(client, w, key="r-1", customer_id=w["mh"], amount="50"))
    assert ok(receive(client, w, key="r-1", customer_id=w["mh"], amount="50")) == first
    refused(receive(client, w, key="r-1", customer_id=w["mh"], amount="51"), 422,
            "Idempotency-Key was already used for a different request")
    second = ok(receive(client, w, key="r-2", customer_id=w["mh"], amount="50"))
    assert second["number"] == first["number"][:-1] + "2"
    assert len(client.get("/receipts", headers=w["h"]).json()) == 2
    assert_receipts_reconcile()


def test_reversing_a_receipt_owes_its_invoices_again_and_takes_back_its_advance(client, books):
    w = books
    first, _ = invoiced(client, w)
    second, _ = invoiced(client, w)
    before = balances(client, w)
    r = ok(receive(client, w, h=w["acct"], customer_id=w["mh"], amount="300"))           # 236 applied, 64 advance
    reverse = lambda h, key=None: client.post(f"/receipts/{r['id']}/reverse", json=REASON,
                                              headers={**h, **({"Idempotency-Key": key} if key else {})})
    counts = posting_counts()
    refused(reverse(w["acct"]), 403, "You cannot reverse your own posting")
    sales = user(client, w, "sam@acme.com", "sales")
    assert reverse(sales).status_code == 403
    assert posting_counts() == counts
    back = ok(reverse(w["h"], key="rev-1"), 200)
    assert ok(reverse(w["h"], key="rev-1"), 200) == back                                  # replayed, not again
    assert (back["status"], back["allocated"], back["unallocated"]) == ("reversed", "0.00", "0.00")
    assert [(a["kind"], a["amount"], a["standing"]) for a in back["allocations"]] == [
        ("allocation", "118.00", False), ("allocation", "118.00", False),
        ("receipt_reversal", "-118.00", False), ("receipt_reversal", "-118.00", False)]
    assert [a["reverses_id"] for a in back["allocations"][2:]] == [a["id"] for a in back["allocations"][:2]]
    assert {(o["status"], o["paid"]) for o in (order_of(client, w, first), order_of(client, w, second))} == {
        ("invoiced", "0.00")}
    assert balances(client, w) == before                                                  # cash, receivables, advances
    refused(reverse(w["h"]), 409, "Already reversed")
    assert [a for a in client.get("/reports/audit", headers=w["h"]).json()
            if (a["entity"], a["action"]) == ("customer_receipt", "reverse")][0]["detail"]["reason"] == REASON["reason"]
    assert_receipts_reconcile()


def test_the_order_page_payment_is_a_receipt_of_its_order(client, books):
    w = books
    so, (i1, i2) = invoiced(client, w, shipments=2)
    other, (i3,) = invoiced(client, w)
    paid = client.post(f"/sales-orders/{so['id']}/payments", headers=w["h"], json={"amount": "150"})
    assert (paid.status_code, paid.json()["paid"], paid.json()["status"]) == (200, "150.00", "invoiced")
    [r] = client.get("/receipts", headers=w["h"]).json()
    assert (r["customer_id"], r["method"], [(a["invoice_id"], a["amount"]) for a in r["allocations"]]) == (
        w["mh"], "other", [(i1["id"], "118.00"), (i2["id"], "32.00")])
    [p] = client.get(f"/sales-orders/{so['id']}/payments", headers=w["h"]).json()
    assert (p["amount"], p["reversed"], p["receipt_id"], p["number"]) == ("150.00", False, r["id"], r["number"])
    both = ok(receive(client, w, customer_id=w["mh"], amount="100", allocations=[
        {"invoice_id": i2["id"], "amount": "40"}, {"invoice_id": i3["id"], "amount": "60"}]))
    listed = lambda order: [(q["receipt_id"], q["amount"]) for q in
                            client.get(f"/sales-orders/{order['id']}/payments", headers=w["h"]).json()]
    assert (listed(so), listed(other)) == ([(r["id"], "150.00"), (both["id"], "40.00")], [(both["id"], "60.00")])
    entry = client.get(f"/sales-orders/{other['id']}/payments", headers=w["h"]).json()[0]["id"]
    assert refused(client.post(f"/sales-orders/{other['id']}/payments/{entry}/reverse", headers=w["h"], json=REASON),
                   409, "This receipt pays other invoices too: reverse it as a receipt") == {
        "receipt_id": both["id"], "number": both["number"]}
    back = client.post(f"/sales-orders/{so['id']}/payments/{p['id']}/reverse", headers=w["h"], json=REASON)
    assert (back.status_code, back.json()["paid"]) == (200, "40.00")
    assert client.get(f"/receipts/{r['id']}", headers=w["h"]).json()["status"] == "reversed"
    assert_receipts_reconcile()


def test_receipts_are_numbered_per_company_and_financial_year(client, books, books_at):
    w = books
    books_at("2027-03-30T06:30:00+00:00")
    invoiced(client, w)
    numbers = [ok(receive(client, w, customer_id=w["mh"], amount="10"))["number"]]
    books_at("2027-04-02T06:30:00+00:00")
    numbers += [ok(receive(client, w, customer_id=w["mh"], amount="10"))["number"] for _ in range(2)]
    assert numbers == ["RC-26-27-000001", "RC-27-28-000001", "RC-27-28-000002"]
    outsider = signup(client, "Other Co", "boss@other.com")
    theirs = client.post("/partners", headers=outsider, json={"kind": "customer", "name": "B", "state_code": "27"}).json()
    assert ok(receive(client, w, h=outsider, customer_id=theirs["id"], amount="5"))["number"] == "RC-27-28-000001"


def test_receipts_are_kept_by_finance_of_their_own_company(client, books):
    w = books
    invoiced(client, w)
    r = ok(receive(client, w, customer_id=w["mh"], amount="10"))
    sales = user(client, w, "sam@acme.com", "sales")
    assert receive(client, w, h=sales, customer_id=w["mh"], amount="10").status_code == 403
    assert client.get("/receipts", headers=sales).status_code == 403
    assert ok(receive(client, w, h=w["acct"], customer_id=w["mh"], amount="10"))["created_by"] != r["created_by"]
    assert [x["id"] for x in client.get("/receipts", headers=w["acct"], params={"customer_id": w["mh"]}).json()][-1] == r["id"]
    outsider = signup(client, "Other Co", "boss@other.com")
    assert client.get(f"/receipts/{r['id']}", headers=outsider).status_code == 404
    assert client.get("/receipts", headers=outsider).json() == []
    assert client.post(f"/receipts/{r['id']}/reverse", headers=outsider, json=REASON).status_code == 404
    assert client.get("/receipts", headers=w["h"], params={"status": "reversed"}).json() == []


def owner(statement: str, **params):
    from app.core.db import engine
    with engine.begin() as c:
        return c.execute(sa.text(statement), params)


def test_the_database_keeps_receipts_whole_even_for_the_owner(client, books):
    if not ON_PG:
        pytest.skip("database triggers: PostgreSQL only")
    w = books
    _, (inv,) = invoiced(client, w)
    _, (theirs,) = invoiced(client, w, customer="pune")
    r = ok(receive(client, w, customer_id=w["mh"], amount="200"))                 # 118 applied, 82 advance
    [a] = r["allocations"]
    for statement in ("UPDATE receipt_allocations SET amount = 1 WHERE id = :a", "DELETE FROM receipt_allocations WHERE id = :a"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            owner(statement, a=a["id"])
    for change in ("amount = amount + 1", "number = 'RC-00-01-000001'", "entry_id = NULL"):
        with pytest.raises(sa.exc.DBAPIError, match="only its status"):
            owner(f"UPDATE customer_receipts SET {change} WHERE id = :r", r=r["id"])
    with pytest.raises(sa.exc.IntegrityError, match="ck_invoice_balances_allocated"):
        owner("UPDATE invoice_balances SET allocated = total + 1 WHERE invoice_id = :i", i=inv["id"])
    with pytest.raises(sa.exc.DBAPIError, match="must have its invoice's total"):
        owner("UPDATE invoice_balances SET total = total + 1 WHERE invoice_id = :i", i=inv["id"])
    with pytest.raises(sa.exc.DBAPIError, match="its own customer's invoice"):
        owner("INSERT INTO receipt_allocations (tenant_id, receipt_id, invoice_id, kind, amount, allocation_date, created_at) "
              "SELECT tenant_id, id, :i, 'allocation', 1, receipt_date, now() FROM customer_receipts WHERE id = :r",
              i=theirs["id"], r=r["id"])
    with pytest.raises(sa.exc.DBAPIError, match="must undo allocation"):
        owner("INSERT INTO receipt_allocations (tenant_id, receipt_id, invoice_id, kind, amount, allocation_date, reverses_id, "
              "created_at) SELECT tenant_id, receipt_id, invoice_id, 'unallocation', -1, allocation_date, id, now() "
              "FROM receipt_allocations WHERE id = :a", a=a["id"])                     # not the exact opposite
    with pytest.raises(sa.exc.DBAPIError, match="has no journal entry"):
        owner("INSERT INTO customer_receipts (tenant_id, number, customer_id, receipt_date, amount, unallocated, method, "
              "status, created_at) SELECT tenant_id, 'RC-99-00-000001', customer_id, receipt_date, 1, 1, 'cash', 'posted', "
              "now() FROM customer_receipts WHERE id = :r", r=r["id"])
    owner("UPDATE customer_receipts SET status = 'reversed', unallocated = 0 WHERE id = :r", r=r["id"])   # allowed
    with pytest.raises(sa.exc.DBAPIError, match="only its status"):
        owner("UPDATE customer_receipts SET status = 'posted' WHERE id = :r", r=r["id"])


def test_receipts_of_one_customer_at_once_never_take_the_same_balance(client, books):
    """Each receipt locks its customer first, so receipts posted at once, oldest first by default, see what the earlier
    ones took: the three invoices are paid exactly, the rest is advances, none deadlocks. Repeated, so a lucky
    interleaving cannot hide a race."""
    if not ON_PG:
        pytest.skip("concurrency: PostgreSQL only")
    w = books
    for _ in range(3):
        invoiced(client, w)                                                       # 3 x 118 open
    with ThreadPoolExecutor(6) as ex:
        answers = [f.result() for f in [ex.submit(receive, client, w, None, None, customer_id=w["mh"], amount="100")
                                        for _ in range(6)]]
    assert [r.status_code for r in answers] == [201] * 6, [r.text for r in answers]
    assert sum(D(r.json()["allocated"]) for r in answers) == 354
    assert sum(D(r.json()["unallocated"]) for r in answers) == 246
    assert balances(client, w)["2300"] == -246
    assert_receipts_reconcile()
