"""Supplier payments (roadmap 1.10): money paid to a supplier, numbered PV-26-27-000001 per company and financial year,
applied to their posted bills by allocations (never more than a bill leaves open, nor than the payment), oldest due
first when none are listed; what no bill takes is the supplier's advance (1500 Supplier Advances), allocated later.
Each bill keeps its own balance and payment status; each PO's paid follows what is allocated to its documents; 2000 is
always the open documents and 1500 the unallocated payments (assert_supplier_payments_reconcile). The PO page's payment
is a payment document of the PO's supplier. A debit note on a paid bill takes back from the payments on it."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, assert_supplier_payments_reconcile, posting_counts, signup, user

REASON = {"reason": "the cheque bounced"}
TODAY = "2026-12-16"


@pytest.fixture
def firm(client, books_at):
    """A Maharashtra company on 2026-12-16: rice (no GST), a warehouse, two suppliers in its state (Pune Grains, 30
    days' terms; Nashik Farms, 10), a customer, an accountant, a second accountant and a purchaser."""
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "RICE": mk("/items", {"sku": "RICE", "name": "Rice", "kind": "raw", "gst_rate": "0"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "pune": mk("/partners", {"kind": "vendor", "name": "Pune Grains", "state_code": "27"}),
         "nashik": mk("/partners", {"kind": "vendor", "name": "Nashik Farms", "state_code": "27",
                                    "payment_terms_days": 10}),
         "cust": mk("/partners", {"kind": "customer", "name": "BuyerCo", "state_code": "27"})}
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    w["acct2"] = user(client, w, "acct2@acme.com", "accountant")
    w["buyer"] = user(client, w, "buyer@acme.com", "purchaser")
    return w


def bought(client, w, qty="10", price="10", vendor="pune") -> tuple[dict, dict]:
    """A PO of rice from vendor, approved and received whole: the PO and its receipt."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w[vendor], "lines": [
        {"item_id": w["RICE"], "qty": qty, "unit_price": price}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": qty}]})
    assert r.status_code == 200, r.text
    return po, client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()[-1]


def billed(client, w, po, qty, price="10", ref=None, due=None, bill_date=TODAY) -> dict:
    r = client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"], json={
        "vendor_ref": ref or f"INV-{po['id']}-{qty}", "bill_date": bill_date, **({"due_date": due} if due else {}),
        "lines": [{"line_id": po["lines"][0]["id"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 201, r.text
    return r.json()


def a_bill(client, w, value="100", vendor="pune", due=None) -> tuple[dict, dict]:
    """A PO of value worth of rice (at 1.00 a kg) received and billed whole: the PO and its posted bill."""
    po, _ = bought(client, w, qty=value, price="1", vendor=vendor)
    return po, billed(client, w, po, value, price="1", due=due)


def pay(client, w, h=None, key=None, **body):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post("/supplier-payments", headers=headers, json={"method": "bank", **body})


def ok(r, status=201) -> dict:
    assert r.status_code == status, r.text
    return r.json()


def refused(r, status, error):
    assert (r.status_code, r.json().get("error")) == (status, error), r.text
    return r.json().get("detail")


def balances(client, w) -> dict[str, D]:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]
    return {a["code"]: D(a["balance"]) for a in tb}


def entries(client, w) -> list[dict]:
    return client.get("/reports/journals", headers=w["h"], params={"ref_type": "VENDOR_PAYMENT", "limit": 200}).json()


def lines_of(entry) -> list[tuple[str, str, str]]:
    return sorted((l["account"], l["debit"], l["credit"]) for l in entry["lines"])


def bill_now(client, w, po, b) -> dict:
    return next(x for x in client.get(f"/purchase-orders/{po['id']}/bills", headers=w["h"]).json() if x["id"] == b["id"])


def po_now(client, w, po) -> dict:
    return client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()


def consistent(client, w):
    b = balances(client, w)
    pay_ = client.get("/reports/payables", headers=w["h"]).json()
    assert D(pay_["total"]) == D(pay_["account_balance"]) == -b.get("2000", D(0))
    adv = client.get("/reports/supplier-advances", headers=w["h"]).json()
    assert adv["matches"] and D(adv["total"]) == b.get("1500", D(0))
    assert_supplier_payments_reconcile()


def test_a_payment_pays_bills_of_several_pos_and_each_bill_and_po_follows(client, firm):
    w = firm
    po1, b1 = a_bill(client, w, "1000")
    po2, b2 = a_bill(client, w, "400")
    before = balances(client, w)
    p = ok(pay(client, w, vendor_id=w["pune"], amount="1200", reference="UTR-1", allocations=[
        {"bill_id": b1["id"], "amount": "1000"}, {"bill_id": b2["id"], "amount": "200"}]))
    assert (p["number"], p["vendor_id"], p["payment_date"], p["amount"], p["allocated"], p["unallocated"], p["method"],
            p["reference"], p["status"]) == ("PV-26-27-000001", w["pune"], TODAY, "1200.00", "1200.00", "0.00", "bank",
                                             "UTR-1", "posted")
    assert [(a["bill_id"], a["number"], a["po_id"], a["po_number"], a["amount"], a["kind"], a["standing"])
            for a in p["allocations"]] == [
        (b1["id"], b1["number"], po1["id"], po1["number"], "1000.00", "allocation", True),
        (b2["id"], b2["number"], po2["id"], po2["number"], "200.00", "allocation", True)]
    assert [(x["paid"], x["balance"], x["payment_status"]) for x in (bill_now(client, w, po1, b1), bill_now(client, w, po2, b2))] \
        == [("1000.00", "0.00", "paid"), ("200.00", "200.00", "partly_paid")]
    assert [(po_now(client, w, x)["paid"], po_now(client, w, x)["cycle"]) for x in (po1, po2)] == \
        [("1000.00", "paid"), ("200.00", "partly_paid")]
    [entry] = entries(client, w)
    assert lines_of(entry) == [("1000", "0.00", "1200.00"), ("2000", "1200.00", "0.00")]
    after = balances(client, w)
    assert (after["1000"] - before["1000"], after["2000"] - before["2000"]) == (-1200, 1200)
    assert [(r["number"], r["paid"], r["open"], r["payment_status"]) for r in
            client.get("/reports/payables", headers=w["acct"]).json()["lines"]] == [(b2["number"], "200.00", "200.00",
                                                                                     "partly_paid")]
    consistent(client, w)


def test_without_allocations_a_payment_pays_the_oldest_due_bills_first_and_the_rest_is_an_advance(client, firm):
    w = firm
    _, late = a_bill(client, w, "300", due="2027-02-01")
    _, early = a_bill(client, w, "200", due="2026-12-20")
    _, theirs = a_bill(client, w, "500", vendor="nashik")
    p = ok(pay(client, w, vendor_id=w["pune"], amount="600", method="upi"))
    assert [(a["bill_id"], a["amount"]) for a in p["allocations"]] == [(early["id"], "200.00"), (late["id"], "300.00")]
    assert (p["allocated"], p["unallocated"], p["method"]) == ("500.00", "100.00", "upi")
    [entry] = entries(client, w)
    assert lines_of(entry) == [("1000", "0.00", "600.00"), ("1500", "100.00", "0.00"), ("2000", "500.00", "0.00")]
    assert balances(client, w)["1500"] == 100
    kept = ok(pay(client, w, vendor_id=w["nashik"], amount="50", method="cash", allocations=[]))
    assert (kept["allocated"], kept["unallocated"], kept["allocations"]) == ("0.00", "50.00", [])
    assert bill_now(client, w, {"id": theirs["po_id"]}, theirs)["payment_status"] == "unpaid"
    adv = client.get("/reports/supplier-advances", headers=w["acct"]).json()
    assert [(v["vendor"], v["unallocated"], [x["number"] for x in v["payments"]]) for v in adv["vendors"]] == [
        ("Nashik Farms", "50.00", [kept["number"]]), ("Pune Grains", "100.00", [p["number"]])]
    assert (adv["total"], adv["account_balance"], adv["matches"]) == ("150.00", "150.00", True)
    consistent(client, w)


def test_allocations_never_exceed_a_bill_balance_nor_the_payment(client, firm):
    w = firm
    po, mine = a_bill(client, w, "100")
    _, theirs = a_bill(client, w, "100", vendor="nashik")
    held_po, _ = bought(client, w, qty="10", price="10")
    held = client.post(f"/purchase-orders/{held_po['id']}/bills", headers=w["h"], json={
        "vendor_ref": "H-1", "bill_date": TODAY,
        "lines": [{"line_id": held_po["lines"][0]["id"], "qty": "10", "unit_price": "20"}]}).json()
    assert held["status"] == "held"
    outsider = signup(client, "Other Co", "boss@other.com")
    counts = posting_counts()
    one = lambda bill_id, amount, total="500": pay(client, w, vendor_id=w["pune"], amount=total,
                                                   allocations=[{"bill_id": bill_id, "amount": amount}])
    assert refused(one(mine["id"], "100.01"), 409, "Allocation exceeds the bill's balance") == {
        "bill_id": mine["id"], "number": mine["number"], "balance": "100.00"}
    refused(one(mine["id"], "60", total="50"), 422, "The allocations come to more than the payment")
    refused(pay(client, w, vendor_id=w["pune"], amount="100", allocations=[
        {"bill_id": mine["id"], "amount": "10"}, {"bill_id": mine["id"], "amount": "10"}]), 422, "A bill is listed twice")
    assert refused(one(theirs["id"], "10"), 404, "Bill not found") == {"bill_ids": [theirs["id"]]}   # another supplier's
    assert refused(one(held["id"], "10"), 409, "Only a posted bill can be paid (this one is held)")["bill_id"] == held["id"]
    refused(pay(client, w, vendor_id=w["cust"], amount="10"), 404, "Vendor not found")
    other_vendor = client.post("/partners", headers=outsider, json={"kind": "vendor", "name": "X", "state_code": "27"}).json()
    refused(pay(client, w, vendor_id=other_vendor["id"], amount="10"), 404, "Vendor not found")
    refused(pay(client, w, h=outsider, vendor_id=other_vendor["id"], amount="10",
                allocations=[{"bill_id": mine["id"], "amount": "10"}]), 404, "Bill not found")   # another company's
    for body in ({"amount": "0"}, {"amount": "-5"}, {"amount": "1.001"}, {"amount": "10", "method": "barter"},
                 {"amount": "10", "reference": ""}):
        assert pay(client, w, **{"vendor_id": w["pune"], **body}).status_code == 422, body
    assert posting_counts() == counts
    assert ok(one(mine["id"], "100", total="100"))["unallocated"] == "0.00"
    refused(one(mine["id"], "0.01", total="1"), 409, "Allocation exceeds the bill's balance")
    assert bill_now(client, w, po, mine)["payment_status"] == "paid"
    consistent(client, w)


def test_a_payment_is_dated_on_or_after_what_it_pays_and_never_in_the_future(client, firm, books_at):
    w = firm
    _, b = a_bill(client, w, "100")
    refused(pay(client, w, vendor_id=w["pune"], amount="10", payment_date="2026-12-17"), 422,
            "Posting date cannot be in the future")
    assert refused(pay(client, w, vendor_id=w["pune"], amount="10", payment_date="2026-12-15", allocations=[
        {"bill_id": b["id"], "amount": "10"}]), 409, "This payment is dated before a bill it pays")["posted"] == TODAY
    early = ok(pay(client, w, vendor_id=w["pune"], amount="10", payment_date="2026-12-15"))   # oldest first: none yet
    assert (early["payment_date"], early["allocated"], early["unallocated"]) == ("2026-12-15", "0.00", "10.00")
    refused(client.post(f"/supplier-payments/{early['id']}/allocations", headers=w["h"],
                        json={"posting_date": "2026-12-14"}), 409, "This document already has a later posting")
    later = ok(client.post(f"/supplier-payments/{early['id']}/allocations", headers=w["h"]), 200)
    assert [(a["bill_id"], a["amount"], a["allocation_date"]) for a in later["allocations"]] == [(b["id"], "10.00", TODAY)]
    consistent(client, w)


def test_supplier_payments_are_idempotent(client, firm):
    w = firm
    a_bill(client, w, "100")
    first = ok(pay(client, w, key="pv-1", vendor_id=w["pune"], amount="60"))
    assert ok(pay(client, w, key="pv-1", vendor_id=w["pune"], amount="60")) == first
    refused(pay(client, w, key="pv-1", vendor_id=w["pune"], amount="61"), 422, "Idempotency-Key was already used for a different request")
    assert len(client.get("/supplier-payments", headers=w["h"]).json()) == 1
    assert len(entries(client, w)) == 1


def test_reversing_a_payment_owes_its_bills_again_and_takes_back_its_advance(client, firm):
    w = firm
    po1, b1 = a_bill(client, w, "100")
    po2, b2 = a_bill(client, w, "100")
    before = balances(client, w)
    p = ok(pay(client, w, h=w["acct"], vendor_id=w["pune"], amount="250"))          # both bills, 50 advance
    reverse = lambda h, key=None: client.post(f"/supplier-payments/{p['id']}/reverse", json=REASON,
                                              headers={**h, **({"Idempotency-Key": key} if key else {})})
    counts = posting_counts()
    refused(reverse(w["acct"]), 403, "You cannot reverse your own posting")
    assert reverse(w["buyer"]).status_code == 403
    assert posting_counts() == counts
    back = ok(reverse(w["acct2"], key="rev-1"), 200)
    assert ok(reverse(w["acct2"], key="rev-1"), 200) == back                             # replayed, not again
    assert (back["status"], back["allocated"], back["unallocated"]) == ("reversed", "0.00", "0.00")
    assert [(a["kind"], a["amount"], a["standing"]) for a in back["allocations"]] == [
        ("allocation", "100.00", False), ("allocation", "100.00", False),
        ("payment_reversal", "-100.00", False), ("payment_reversal", "-100.00", False)]
    assert [a["reverses_id"] for a in back["allocations"][2:]] == [a["id"] for a in back["allocations"][:2]]
    assert {(bill_now(client, w, po, b)["payment_status"], po_now(client, w, po)["paid"])
            for po, b in ((po1, b1), (po2, b2))} == {("unpaid", "0.00")}
    assert balances(client, w) == before                                                 # cash, payables, advances
    refused(reverse(w["h"]), 409, "Already reversed")
    refused(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["h"]), 409, "This payment is reversed")
    assert [a for a in client.get("/reports/audit", headers=w["h"]).json()
            if (a["entity"], a["action"]) == ("supplier_payment", "reverse")][0]["detail"]["reason"] == REASON["reason"]
    consistent(client, w)


def test_an_advance_is_allocated_later_and_an_allocation_taken_off_again(client, firm):
    w = firm
    po1, b1 = a_bill(client, w, "100")
    p = ok(pay(client, w, h=w["acct"], vendor_id=w["pune"], amount="300", allocations=[]))
    refused(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["h"], json={"allocations": [
        {"bill_id": b1["id"], "amount": "300.01"}]}), 409, "The allocations come to more than the payment has left")
    p = ok(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["acct"]), 200)   # oldest first: b1
    assert (p["allocated"], p["unallocated"]) == ("100.00", "200.00")
    po2, b2 = a_bill(client, w, "150")
    p = ok(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["acct"], json={"allocations": [
        {"bill_id": b2["id"], "amount": "150"}]}), 200)
    assert (p["allocated"], p["unallocated"]) == ("250.00", "50.00")
    refused(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["acct"]), 409,
            "No open bill of this supplier is dated on or before this day")
    alloc = p["allocations"][0]
    take_off = lambda h: client.post(f"/supplier-payments/{p['id']}/allocations/{alloc['id']}/reverse", headers=h,
                                     json={"reason": "keyed against the wrong bill"})
    refused(take_off(w["acct"]), 403, "You cannot reverse your own posting")
    p = ok(take_off(w["acct2"]), 200)
    assert (p["allocated"], p["unallocated"], p["allocations"][-1]["kind"], p["allocations"][-1]["reverses_id"]) == \
        ("150.00", "150.00", "unallocation", alloc["id"])
    refused(take_off(w["acct2"]), 409, "Already reversed")
    assert client.post(f"/supplier-payments/{p['id']}/allocations/{p['allocations'][-1]['id']}/reverse",
                       headers=w["acct2"], json=REASON).status_code == 404       # an undoing is not undone
    assert bill_now(client, w, po1, b1)["payment_status"] == "unpaid"
    assert [lines_of(e) for e in sorted(entries(client, w), key=lambda e: e["id"])] == [
        [("1000", "0.00", "300.00"), ("1500", "300.00", "0.00")],
        [("1500", "0.00", "100.00"), ("2000", "100.00", "0.00")],
        [("1500", "0.00", "150.00"), ("2000", "150.00", "0.00")],
        [("1500", "100.00", "0.00"), ("2000", "0.00", "100.00")]]
    p = ok(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["acct"]), 200)    # b1 again
    assert (p["unallocated"], bill_now(client, w, po1, b1)["payment_status"]) == ("50.00", "paid")
    refused(client.post(f"/supplier-payments/{p['id']}/allocations", headers=w["acct"], json={"allocations": [
        {"bill_id": b1["id"], "amount": "1"}]}), 409, "Allocation exceeds the bill's balance")
    consistent(client, w)


def test_the_po_page_payment_is_a_payment_document_of_its_supplier(client, firm):
    w = firm
    po, rec = bought(client, w, qty="20", price="10")
    b1 = billed(client, w, po, "10", ref="A")                                           # 100
    b2 = billed(client, w, po, "10", ref="B")                                           # 100
    other, ob = a_bill(client, w, "100")
    paid = client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "150"})
    assert (paid.status_code, paid.json()["paid"], paid.json()["cycle"]) == (200, "150.00", "partly_paid")
    refused(client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "50.01"}), 409,
            "Payment must be positive and not exceed the amount due")
    [p] = client.get("/supplier-payments", headers=w["h"]).json()
    assert (p["vendor_id"], p["method"], [(a["bill_id"], a["amount"]) for a in p["allocations"]]) == (
        w["pune"], "other", [(b1["id"], "100.00"), (b2["id"], "50.00")])
    [row] = client.get(f"/purchase-orders/{po['id']}/payments", headers=w["h"]).json()
    assert (row["amount"], row["reversed"], row["payment_id"], row["number"]) == ("150.00", False, p["id"], p["number"])
    both = ok(pay(client, w, vendor_id=w["pune"], amount="100", allocations=[
        {"bill_id": b2["id"], "amount": "40"}, {"bill_id": ob["id"], "amount": "60"}]))
    listed = lambda order: [(q["payment_id"], q["amount"]) for q in
                            client.get(f"/purchase-orders/{order['id']}/payments", headers=w["h"]).json()]
    assert (listed(po), listed(other)) == ([(p["id"], "150.00"), (both["id"], "40.00")], [(both["id"], "60.00")])
    entry = client.get(f"/purchase-orders/{other['id']}/payments", headers=w["h"]).json()[0]["id"]
    assert refused(client.post(f"/purchase-orders/{other['id']}/payments/{entry}/reverse", headers=w["acct"], json=REASON),
                   409, "This payment pays other documents too: reverse it as a payment") == {
        "payment_id": both["id"], "number": both["number"]}
    back = client.post(f"/purchase-orders/{po['id']}/payments/{row['id']}/reverse", headers=w["acct"], json=REASON)
    assert (back.status_code, back.json()["paid"]) == (200, "40.00")
    assert client.get(f"/supplier-payments/{p['id']}", headers=w["h"]).json()["status"] == "reversed"
    consistent(client, w)


def test_supplier_payments_are_numbered_per_company_and_financial_year(client, firm, books_at):
    w = firm
    books_at("2027-03-30T06:30:00+00:00")
    numbers = [ok(pay(client, w, vendor_id=w["pune"], amount="10"))["number"]]
    books_at("2027-04-02T06:30:00+00:00")
    numbers += [ok(pay(client, w, vendor_id=w["pune"], amount="10"))["number"] for _ in range(2)]
    assert numbers == ["PV-26-27-000001", "PV-27-28-000001", "PV-27-28-000002"]
    outsider = signup(client, "Other Co", "boss@other.com")
    theirs = client.post("/partners", headers=outsider, json={"kind": "vendor", "name": "B", "state_code": "27"}).json()
    assert ok(pay(client, w, h=outsider, vendor_id=theirs["id"], amount="5"))["number"] == "PV-27-28-000001"


def test_supplier_payments_are_kept_by_finance_of_their_own_company(client, firm):
    w = firm
    _, b = a_bill(client, w, "100")
    p = ok(pay(client, w, vendor_id=w["pune"], amount="150"))
    for role in ("purchaser", "approver", "warehouse", "sales"):
        h = w["buyer"] if role == "purchaser" else user(client, w, f"{role}@acme.com", role)
        assert pay(client, w, h=h, vendor_id=w["pune"], amount="1").status_code == 403, role
        assert client.post(f"/supplier-payments/{p['id']}/allocations", headers=h).status_code == 403, role
        assert client.get(f"/vendors/{w['pune']}/open-bills", headers=h).status_code == 403, role
    outsider = signup(client, "Other Co", "boss@other.com")
    for path in (f"/supplier-payments/{p['id']}",):
        assert client.get(path, headers=outsider).status_code == 404
    assert client.get("/supplier-payments", headers=outsider).json() == []
    for path, body in ((f"/supplier-payments/{p['id']}/allocations", {}), (f"/supplier-payments/{p['id']}/reverse", REASON),
                       (f"/supplier-payments/{p['id']}/allocations/{p['allocations'][0]['id']}/reverse", REASON)):
        assert client.post(path, headers=outsider, json=body).status_code == 404, path
    assert client.get(f"/vendors/{w['pune']}/open-bills", headers=outsider).status_code == 404
    assert client.get("/reports/supplier-advances", headers=outsider).json()["vendors"] == []
    listed = client.get("/supplier-payments", headers=w["acct"], params={"vendor_id": w["pune"], "status": "posted",
                                                                         "from": TODAY, "to": TODAY}).json()
    assert [x["id"] for x in listed] == [p["id"]]
    assert client.get("/supplier-payments", headers=w["acct"], params={"status": "lost"}).status_code == 422


def test_the_new_payment_screen_lists_the_suppliers_open_documents_oldest_due_first(client, firm):
    w = firm
    po1, late = a_bill(client, w, "300", due="2027-02-01")
    po2, early = a_bill(client, w, "200", due="2026-12-20")
    _, paid_off = a_bill(client, w, "50", due="2026-12-18")
    a_bill(client, w, "70", vendor="nashik")
    ok(pay(client, w, vendor_id=w["pune"], amount="50", allocations=[{"bill_id": paid_off["id"], "amount": "50"}]))
    ok(pay(client, w, vendor_id=w["pune"], amount="20", allocations=[{"bill_id": early["id"], "amount": "20"}]))
    docs = client.get(f"/vendors/{w['pune']}/open-bills", headers=w["acct"]).json()
    assert [(d["bill_id"], d["number"], d["po_number"], d["due_date"], d["amount"], d["paid"], d["balance"],
             d["payment_status"]) for d in docs] == [
        (early["id"], early["number"], po2["number"], "2026-12-20", "200.00", "20.00", "180.00", "partly_paid"),
        (late["id"], late["number"], po1["number"], "2027-02-01", "300.00", "0.00", "300.00", "unpaid")]
    assert client.get(f"/vendors/{w['cust']}/open-bills", headers=w["acct"]).status_code == 404


def test_a_debit_note_on_a_paid_bill_takes_back_from_its_payments_newest_first(client, firm):
    """Two bills of one PO (100 each) paid by two payments; 3 of the goods go back: the debit note (30) takes 30 off
    the newest bill (1.9), which was fully paid, so 30 of the payments on it go back to their advances (Dr 1500), the
    newest allocation first: all 20 of the second payment's, then 10 of the first's; the older bill is untouched. The advance pays a later bill; reversing the payment then gives
    back to the bill only what it still holds, and 1500 ends at 0."""
    w = firm
    po, rec = bought(client, w, qty="20", price="10")
    b1 = billed(client, w, po, "10", ref="A")
    b2 = billed(client, w, po, "10", ref="B")
    first = ok(pay(client, w, h=w["acct"], vendor_id=w["pune"], amount="80", allocations=[{"bill_id": b2["id"], "amount": "80"}]))
    second = ok(pay(client, w, h=w["acct"], vendor_id=w["pune"], amount="120", allocations=[
        {"bill_id": b2["id"], "amount": "20"}, {"bill_id": b1["id"], "amount": "100"}]))
    r = client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json={
        "lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": "3"}], "reason": "damaged in transit"})
    assert r.status_code == 201, r.text
    dn = r.json()["debit_note"]
    assert (dn["total"], dn["ap_amount"], dn["advance_amount"]) == ("30.00", "0.00", "30.00")
    second = client.get(f"/supplier-payments/{second['id']}", headers=w["h"]).json()
    assert (second["allocated"], second["unallocated"]) == ("100.00", "20.00")
    first = client.get(f"/supplier-payments/{first['id']}", headers=w["h"]).json()
    assert (first["allocated"], first["unallocated"]) == ("70.00", "10.00")
    assert [(a["kind"], a["amount"]) for a in first["allocations"]] == [
        ("allocation", "80.00"), ("debit_note", "-80.00"), ("allocation", "70.00")]
    assert [(x["paid"], x["debited"], x["balance"], x["payment_status"]) for x in
            (bill_now(client, w, po, b2), bill_now(client, w, po, b1))] == [
        ("70.00", "30.00", "0.00", "paid"), ("100.00", "0.00", "0.00", "paid")]
    assert (po_now(client, w, po)["paid"], po_now(client, w, po)["debited"], po_now(client, w, po)["advanced"]) == \
        ("170.00", "30.00", "30.00")
    assert balances(client, w)["1500"] == 30
    consistent(client, w)
    po2, b3 = a_bill(client, w, "25")
    ok(client.post(f"/supplier-payments/{second['id']}/allocations", headers=w["acct"]), 200)    # 20 of b3
    back = ok(client.post(f"/supplier-payments/{second['id']}/reverse", headers=w["acct2"], json=REASON), 200)
    assert back["status"] == "reversed"
    assert [(x["paid"], x["balance"]) for x in (bill_now(client, w, po, b1), bill_now(client, w, po2, b3))] == [
        ("0.00", "100.00"), ("0.00", "25.00")]
    assert balances(client, w)["1500"] == 10                                         # the first payment's advance
    consistent(client, w)


def test_a_bill_is_reversed_only_once_nothing_is_paid_on_it(client, firm):
    w = firm
    po, rec = bought(client, w, qty="20", price="10")
    b1 = billed(client, w, po, "10", ref="A")
    b2 = billed(client, w, po, "10", ref="B")
    p = ok(pay(client, w, vendor_id=w["pune"], amount="50", allocations=[{"bill_id": b1["id"], "amount": "50"}]))
    rev = lambda b: client.post(f"/purchase-orders/{po['id']}/bills/{b['id']}/reverse", headers=w["acct"], json=REASON)
    assert refused(rev(b1), 409, "Reverse the supplier payments first") == {"bill_id": b1["id"], "paid": "50.00"}
    assert ok(rev(b2), 200)["status"] == "reversed"
    assert bill_now(client, w, po, b2)["balance"] == "0.00"
    refused(pay(client, w, vendor_id=w["pune"], amount="1", allocations=[{"bill_id": b2["id"], "amount": "1"}]), 409,
            "Only a posted bill can be paid (this one is reversed)")
    take = client.post(f"/supplier-payments/{p['id']}/allocations/{p['allocations'][0]['id']}/reverse",
                       headers=w["acct"], json=REASON)
    assert take.status_code == 200, take.text
    assert ok(rev(b1), 200)["status"] == "reversed"
    assert client.get(f"/vendors/{w['pune']}/open-bills", headers=w["h"]).json() == []
    consistent(client, w)


def owner(statement: str, **params):
    from app.core.db import engine
    with engine.begin() as c:
        return c.execute(sa.text(statement), params)


def test_the_database_keeps_supplier_payments_whole_even_for_the_owner(client, firm):
    if not ON_PG:
        pytest.skip("database triggers: PostgreSQL only")
    w = firm
    po, b = a_bill(client, w, "100")
    _, theirs = a_bill(client, w, "100", vendor="nashik")
    p = ok(pay(client, w, vendor_id=w["pune"], amount="200"))                     # 100 applied, 100 advance
    [a] = p["allocations"]
    for statement in ("UPDATE supplier_payment_allocations SET amount = 1 WHERE id = :a",
                      "DELETE FROM supplier_payment_allocations WHERE id = :a"):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            owner(statement, a=a["id"])
    for change in ("amount = amount + 1", "number = 'PV-00-01-000001'", "entry_id = NULL", "vendor_id = vendor_id + 1"):
        with pytest.raises(sa.exc.DBAPIError, match="only its status"):
            owner(f"UPDATE supplier_payments SET {change} WHERE id = :p", p=p["id"])
    with pytest.raises(sa.exc.IntegrityError, match="ck_bill_balances_allocated"):
        owner("UPDATE bill_balances SET allocated = total + 1 WHERE bill_id = :b", b=b["id"])
    with pytest.raises(sa.exc.DBAPIError, match="must have its bill's value"):
        owner("UPDATE bill_balances SET total = total + 1 WHERE bill_id = :b", b=b["id"])
    with pytest.raises(sa.exc.DBAPIError, match="only its total, allocated and debited"):
        owner("UPDATE bill_balances SET due_date = due_date + 1 WHERE bill_id = :b", b=b["id"])
    with pytest.raises(sa.exc.DBAPIError, match="its own supplier's document"):
        owner("INSERT INTO supplier_payment_allocations (tenant_id, payment_id, balance_id, kind, amount, allocation_date, "
              "created_at) SELECT p.tenant_id, p.id, x.id, 'allocation', 1, p.payment_date, now() FROM supplier_payments p, "
              "bill_balances x WHERE p.id = :p AND x.bill_id = :b", b=theirs["id"], p=p["id"])
    with pytest.raises(sa.exc.DBAPIError, match="must undo allocation"):
        owner("INSERT INTO supplier_payment_allocations (tenant_id, payment_id, balance_id, kind, amount, allocation_date, "
              "reverses_id, created_at) SELECT tenant_id, payment_id, balance_id, 'unallocation', -1, allocation_date, id, "
              "now() FROM supplier_payment_allocations WHERE id = :a", a=a["id"])     # not the exact opposite
    with pytest.raises(sa.exc.DBAPIError, match="has no journal entry"):
        owner("INSERT INTO supplier_payments (tenant_id, number, vendor_id, payment_date, amount, unallocated, method, "
              "status, created_at) SELECT tenant_id, 'PV-99-00-000001', vendor_id, payment_date, 1, 1, 'cash', 'posted', "
              "now() FROM supplier_payments WHERE id = :p", p=p["id"])
    owner("UPDATE supplier_payments SET status = 'reversed', unallocated = 0 WHERE id = :p", p=p["id"])   # allowed
    with pytest.raises(sa.exc.DBAPIError, match="only its status"):
        owner("UPDATE supplier_payments SET status = 'posted' WHERE id = :p", p=p["id"])


def test_payments_to_one_supplier_at_once_never_take_the_same_balance(client, firm):
    """Each payment locks its supplier first, so payments posted at once, oldest due first by default, see what the
    earlier ones took: the three bills are paid exactly, the rest is advances, none deadlocks. Repeated, so a lucky
    interleaving cannot hide a race."""
    if not ON_PG:
        pytest.skip("concurrency: PostgreSQL only")
    w = firm
    for _ in range(3):
        a_bill(client, w, "118")                                                   # 3 x 118 open
    with ThreadPoolExecutor(6) as ex:
        answers = [f.result() for f in [ex.submit(pay, client, w, None, None, vendor_id=w["pune"], amount="100")
                                        for _ in range(6)]]
    assert [r.status_code for r in answers] == [201] * 6, [r.text for r in answers]
    assert sum(D(r.json()["allocated"]) for r in answers) == 354
    assert sum(D(r.json()["unallocated"]) for r in answers) == 246
    assert balances(client, w)["1500"] == 246
    assert len({r.json()["number"] for r in answers}) == 6
    consistent(client, w)


def test_a_payment_and_a_debit_note_on_its_bill_at_once_both_hold(client, firm):
    """A payment allocating to a bill and a return whose debit note takes value off the same bill, at once: they lock
    the bill's balance in one order, so one waits for the other and the bill never ends over-settled."""
    if not ON_PG:
        pytest.skip("concurrency: PostgreSQL only")
    w = firm
    for _ in range(3):
        po, rec = bought(client, w, qty="10", price="10")
        b = billed(client, w, po, "10")
        ok(pay(client, w, vendor_id=w["pune"], amount="60", allocations=[{"bill_id": b["id"], "amount": "60"}]))
        back = lambda: client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json={
            "lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": "6"}], "reason": "damaged"})
        more = lambda: pay(client, w, vendor_id=w["pune"], amount="40", allocations=[{"bill_id": b["id"], "amount": "40"}])
        with ThreadPoolExecutor(2) as ex:
            r1, r2 = [f.result() for f in (ex.submit(back), ex.submit(more))]
        assert r1.status_code == 201, r1.text
        assert r2.status_code in (201, 409), r2.text
        now = bill_now(client, w, po, b)
        assert D(now["paid"]) + D(now["debited"]) <= D(now["value"])
    consistent(client, w)
