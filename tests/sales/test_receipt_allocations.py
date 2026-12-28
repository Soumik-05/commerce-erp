"""Advances and allocations (roadmap 1.6): what a receipt keeps as the customer's advance is applied to their invoices
later (Dr 2300 / Cr 1100), and an allocation keyed against the wrong invoice is taken off again (Dr 1100 / Cr 2300, a
new row, once). Invoices show what is paid on them and can be listed by it; the customer advances report equals 2300
and receivables show the advances next to what is owed."""
from decimal import Decimal as D

from tests.conftest import assert_receipts_reconcile, signup, user
from tests.sales.test_receipts import REASON, balances, books, invoiced, ok, order_of, receipt_entries, receive, refused, \
    lines_of

__all__ = ["books"]                     # the fixture, used by name


def allocate(client, w, r, h=None, key=None, **body):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/receipts/{r['id']}/allocations", headers=headers, json=body or None)


def unallocate(client, w, r, a, h=None, key=None):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/receipts/{r['id']}/allocations/{a['id']}/reverse", headers=headers, json=REASON)


def invoice(client, w, i) -> dict:
    return client.get(f"/invoices/{i['id']}", headers=w["h"]).json()


def test_an_advance_is_allocated_later_to_the_oldest_invoices_or_to_those_listed(client, books):
    w = books
    r = ok(receive(client, w, customer_id=w["mh"], amount="300", allocations=[]))      # all of it an advance
    assert (r["allocated"], r["unallocated"], r["allocations"]) == ("0.00", "300.00", [])
    refused(allocate(client, w, r), 409, "No open invoice of this customer is dated on or before this day")
    first, (i1,) = invoiced(client, w)
    second, (i2,) = invoiced(client, w)
    third, (i3,) = invoiced(client, w)
    later = ok(allocate(client, w, r, allocations=[{"invoice_id": i3["id"], "amount": "100"}]), 200)
    assert (later["allocated"], later["unallocated"]) == ("100.00", "200.00")
    assert (order_of(client, w, third)["paid"], invoice(client, w, i3)["payment_status"]) == ("100.00", "partly_paid")
    rest = ok(allocate(client, w, r, key="alloc-1"), 200)                         # oldest first: i1, then 82 of i2
    assert ok(allocate(client, w, r, key="alloc-1"), 200) == rest                 # replayed, not again
    assert [(a["invoice_id"], a["amount"]) for a in rest["allocations"]] == [
        (i3["id"], "100.00"), (i1["id"], "118.00"), (i2["id"], "82.00")]
    assert (rest["unallocated"], order_of(client, w, first)["status"], order_of(client, w, second)["paid"]) == (
        "0.00", "paid", "82.00")
    refused(allocate(client, w, r), 409, "This receipt has nothing left to allocate")
    entries = receipt_entries(client, w)
    assert sorted(lines_of(e) for e in entries) == sorted([
        [("1000", "300.00", "0.00"), ("2300", "0.00", "300.00")],
        [("1100", "0.00", "100.00"), ("2300", "100.00", "0.00")],
        [("1100", "0.00", "200.00"), ("2300", "200.00", "0.00")]])
    assert (balances(client, w).get("2300", D(0)), balances(client, w)["1100"]) == (D("0.00"), D("54.00"))   # 354 - 300
    assert [a["action"] for a in client.get("/reports/audit", headers=w["h"]).json()
            if a["entity"] == "customer_receipt"].count("allocate") == 2
    assert_receipts_reconcile()


def test_a_later_allocation_is_checked_like_a_receipt(client, books, books_at):
    w = books
    _, (i1,) = invoiced(client, w)
    elsewhere, (other,) = invoiced(client, w, customer="pune")
    r = ok(receive(client, w, customer_id=w["mh"], amount="50", allocations=[]))
    detail = refused(allocate(client, w, r, allocations=[{"invoice_id": i1["id"], "amount": "60"}]), 409,
                     "The allocations come to more than the receipt has left")
    assert detail == {"unallocated": "50.00"}
    assert refused(allocate(client, w, r, allocations=[{"invoice_id": other["id"], "amount": "10"}]), 404,
                   "Invoice not found") == {"invoice_ids": [other["id"]]}               # another customer's
    refused(allocate(client, w, r, allocations=[{"invoice_id": i1["id"], "amount": "10"},
                                                {"invoice_id": i1["id"], "amount": "10"}]), 422, "An invoice is listed twice")
    big = ok(receive(client, w, customer_id=w["mh"], amount="500", allocations=[]))
    ok(allocate(client, w, big, allocations=[{"invoice_id": i1["id"], "amount": "100"}]), 200)
    assert refused(allocate(client, w, r, allocations=[{"invoice_id": i1["id"], "amount": "20"}]), 409,
                   "Allocation exceeds the invoice's balance")["balance"] == "18.00"
    for bad in ("0", "-1", "1.001"):
        assert allocate(client, w, r, allocations=[{"invoice_id": i1["id"], "amount": bad}]).status_code == 422
    assert allocate(client, w, r, posting_date="2999-01-01").status_code == 422             # never in the future
    refused(allocate(client, w, r, posting_date="2000-01-01"), 409, "This document already has a later posting")
    ok(client.post(f"/receipts/{r['id']}/reverse", headers=w["h"], json=REASON), 200)
    refused(allocate(client, w, r), 409, "This receipt is reversed")
    assert client.post("/receipts/999999/allocations", headers=w["h"]).status_code == 404
    assert_receipts_reconcile()


def test_an_allocation_is_taken_off_once_back_to_the_advance(client, books):
    w = books
    so, (i1,) = invoiced(client, w)
    r = ok(receive(client, w, h=w["acct"], customer_id=w["mh"], amount="118"))
    assert order_of(client, w, so)["status"] == "paid"
    [a] = r["allocations"]
    refused(unallocate(client, w, r, a, h=w["acct"]), 403, "You cannot reverse your own posting")
    assert unallocate(client, w, r, a, h=user(client, w, "clerk@acme.com", "sales")).status_code == 403
    assert allocate(client, w, r, h=user(client, w, "boss@acme.com", "approver")).status_code == 403
    back = ok(unallocate(client, w, r, a, key="off-1"), 200)
    assert ok(unallocate(client, w, r, a, key="off-1"), 200) == back
    assert (back["allocated"], back["unallocated"]) == ("0.00", "118.00")
    off = back["allocations"][1]
    assert (off["kind"], off["amount"], off["reverses_id"], off["standing"], back["allocations"][0]["standing"]) == (
        "unallocation", "-118.00", a["id"], False, False)
    so_now = order_of(client, w, so)
    assert (so_now["status"], so_now["paid"], invoice(client, w, i1)["payment_status"]) == ("invoiced", "0.00", "unpaid")
    refused(unallocate(client, w, r, a), 409, "Already reversed")
    refused(unallocate(client, w, r, off), 404, "Allocation not found")                  # an undoing is not undone
    assert [("1100", "118.00", "0.00"), ("2300", "0.00", "118.00")] in [lines_of(e) for e in receipt_entries(client, w)]
    assert balances(client, w)["2300"] == D("-118.00")
    again = ok(allocate(client, w, r), 200)                                              # and allocated again
    assert (again["unallocated"], order_of(client, w, so)["status"]) == ("0.00", "paid")
    ok(client.post(f"/receipts/{r['id']}/reverse", headers=w["h"], json=REASON), 200)
    assert (order_of(client, w, so)["paid"], balances(client, w).get("2300", D(0))) == ("0.00", D("0.00"))
    [audit] = [x for x in client.get("/reports/audit", headers=w["h"]).json()
               if (x["entity"], x["action"]) == ("customer_receipt", "unallocate")]
    assert (audit["detail"]["reason"], audit["detail"]["amount"]) == (REASON["reason"], "118.00")
    assert_receipts_reconcile()


def test_invoices_show_what_is_paid_and_are_listed_by_it(client, books):
    w = books
    _, (i1, i2, i3) = invoiced(client, w, shipments=3)
    ok(receive(client, w, customer_id=w["mh"], amount="150"))                        # i1 paid, i2 32 of 118
    assert [(x["number"], x["paid"], x["balance"], x["payment_status"]) for x in
            client.get("/invoices", headers=w["h"]).json()] == [
        (i3["number"], "0.00", "118.00", "unpaid"), (i2["number"], "32.00", "86.00", "partly_paid"),
        (i1["number"], "118.00", "0.00", "paid")]
    by = lambda s: [x["id"] for x in client.get("/invoices", headers=w["h"], params={"payment_status": s}).json()]
    assert (by("paid"), by("partly_paid"), by("unpaid"), by("open")) == (
        [i1["id"]], [i2["id"]], [i3["id"]], [i3["id"], i2["id"]])
    assert client.get("/invoices", headers=w["h"], params={"payment_status": "late"}).status_code == 422
    assert [x["payment_status"] for x in client.get(f"/sales-orders/{i1['so_id']}/invoices", headers=w["h"]).json()] == [
        "paid", "partly_paid", "unpaid"]
    opened = client.get(f"/customers/{w['mh']}/open-invoices", headers=w["acct"]).json()
    assert [(x["id"], x["balance"]) for x in opened] == [(i2["id"], "86.00"), (i3["id"], "118.00")]
    assert client.get(f"/customers/{w['vendor']}/open-invoices", headers=w["h"]).status_code == 404
    assert client.get(f"/customers/{w['mh']}/open-invoices",
                      headers=user(client, w, "clerk@acme.com", "sales")).status_code == 403
    outsider = signup(client, "Other Co", "boss@other.com")
    assert client.get(f"/customers/{w['mh']}/open-invoices", headers=outsider).status_code == 404


def test_customer_advances_equal_2300_and_receivables_show_them(client, books):
    w = books
    _, (i1,) = invoiced(client, w)
    invoiced(client, w, customer="pune")
    ok(receive(client, w, customer_id=w["mh"], amount="200"))                          # 118 paid, 82 advance
    kept = ok(receive(client, w, customer_id=w["pune"], amount="40", allocations=[]))
    gone = ok(receive(client, w, customer_id=w["pune"], amount="5", allocations=[]))
    ok(client.post(f"/receipts/{gone['id']}/reverse", headers=w["h"], json=REASON), 200)
    report = client.get("/reports/customer-advances", headers=w["h"]).json()
    assert [(c["customer"], c["unallocated"], [x["unallocated"] for x in c["receipts"]]) for c in report["customers"]] == [
        ("Mumbai Mart", "82.00", ["82.00"]), ("Pune Stores", "40.00", ["40.00"])]
    assert (report["total"], report["account_balance"]) == ("122.00", "122.00")
    assert report["customers"][1]["receipts"][0]["number"] == kept["number"]
    owed = client.get("/reports/receivables", headers=w["h"]).json()
    assert (owed["total"], owed["account_balance"], owed["advances"], owed["net"]) == ("118.00", "118.00", "122.00", "-4.00")
    assert client.get("/reports/customer-advances", headers=user(client, w, "clerk@acme.com", "sales")).status_code == 403
    outsider = signup(client, "Other Co", "boss@other.com")
    assert client.get("/reports/customer-advances", headers=outsider).json() == {
        "customers": [], "total": "0.00", "account_balance": "0.00"}
    assert_receipts_reconcile()
