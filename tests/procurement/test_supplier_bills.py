"""Supplier bills with three-way match (roadmap 0.2.7). A receipt owes the supplier through GRNI (Dr Inventory / Cr
GRNI at the PO price); a bill against received PO lines moves it to payables (Dr GRNI at the received value being
billed, Cr AP at the bill amount, the difference to Purchase Price Variance), and only billed, unpaid amounts are paid.
A bill line priced beyond either company limit holds the whole bill for approval; one over the received, unbilled
quantity is refused."""
import importlib.util
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, login, posting_counts, signup, user

TODAY = "2026-12-13"          # the company's today in these tests (noon in India)
NOT_BILLABLE = "Bill exceeds received, unbilled quantity"
DUPLICATE = "This supplier bill is already recorded"


def D(x):
    return Decimal(str(x))


@pytest.fixture
def w(world, books_at):
    books_at("2026-12-13T06:30:00+00:00")
    return world


def balances(client, h) -> dict:
    tb = client.get("/reports/trial-balance", headers=h).json()
    assert D(tb["total_debit"]) == D(tb["total_credit"])
    return {a["code"]: D(a["balance"]) for a in tb["accounts"]}


def refused(r, status, error):
    assert (r.status_code, r.json().get("error")) == (status, error), r.text
    return r.json()["detail"]


def me(client, h) -> int:
    return client.get("/me", headers=h).json()["id"]


def received(client, w, steel="100", bolt="400", price="10", got=None, vendor=None) -> dict:
    """An approved PO for steel at price and bolts at 1, received in full or as got ({"steel": qty, ...}): the PO."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": vendor or w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": steel, "unit_price": price}, {"item_id": w["bolt"], "qty": bolt, "unit_price": "1"}]})
    assert po.status_code == 201, po.text
    po = po.json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    got = {"steel": steel, "bolt": bolt} if got is None else got
    if got:
        receive(client, w, po, **got)
    return po


def receive(client, w, po, **qty):
    lines = {l["item_id"]: l["id"] for l in po["lines"]}
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": lines[w[k]], "qty": v} for k, v in qty.items()]})
    assert r.status_code == 200, r.text


def bill(client, w, po, ref="INV-001", h=None, bill_date=TODAY, **lines):
    """POST a bill against po: steel=(qty, unit price), bolt=(qty, unit price)."""
    ids = {l["item_id"]: l["id"] for l in po["lines"]}
    return client.post(f"/purchase-orders/{po['id']}/bills", headers=h or w["h"], json={
        "vendor_ref": ref, "bill_date": bill_date,
        "lines": [{"line_id": ids[w[k]], "qty": q, "unit_price": p} for k, (q, p) in lines.items()]})


def pay(client, w, po, amount):
    return client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": amount})


def fresh(client, w, po) -> dict:
    return client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()


def test_a_receipt_owes_grni_and_a_matched_bill_moves_it_to_payables(client, w):
    po = received(client, w)
    b = balances(client, w["h"])
    assert (b["1200"], b["2200"], b["2000"]) == (1400, -1400, 0)
    r = bill(client, w, po, steel=("100", "10"), bolt=("400", "1"))
    assert r.status_code == 201, r.text
    got = r.json()
    lines = {l["item_id"]: l["id"] for l in po["lines"]}
    assert got == {
        "id": got["id"], "number": "BILL-00001", "po_id": po["id"], "vendor_id": w["vendor"], "vendor_ref": "INV-001",
        "bill_date": TODAY, "due_date": "2027-01-12", "status": "posted", "value": "1400.00", "variance": "0.00",
        "posting_date": TODAY, "created_by": me(client, w["h"]), "approved_by": None,
        # GST (roadmap 1.4): SteelCo has no GSTIN, so it charges none
        "net_total": "1400.00", "tax_total": "0.00", "supply": None, "cgst_total": "0.00", "sgst_total": "0.00",
        "igst_total": "0.00", "lines": [
            {"po_line_id": lines[w["steel"]], "item_id": w["steel"], "qty": "100.0000", "unit_price": "10.00",
             "value": "1000.00", "grni_value": "1000.00", "held_for": [], "hsn_code": None, "debited_qty": "0.0000", "gst_rate": "0.00",
             "cgst": "0.00", "sgst": "0.00", "igst": "0.00"},
            {"po_line_id": lines[w["bolt"]], "item_id": w["bolt"], "qty": "400.0000", "unit_price": "1.00",
             "value": "400.00", "grni_value": "400.00", "held_for": [], "hsn_code": None, "debited_qty": "0.0000", "gst_rate": "0.00",
             "cgst": "0.00", "sgst": "0.00", "igst": "0.00"}],
        "paid": "0.00", "debited": "0.00", "balance": "1400.00", "payment_status": "unpaid"}
    b = balances(client, w["h"])
    assert (b["1200"], b["2200"], b["2000"], b["5100"]) == (1400, 0, -1400, 0)
    now = fresh(client, w, po)
    assert (now["billed"], [l["billed_qty"] for l in now["lines"]]) == ("1400.00", ["100.0000", "400.0000"])
    assert client.get(f"/purchase-orders/{po['id']}/bills", headers=w["h"]).json() == [{**got, "can_reverse": True}]  # 1.11
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_price_differences_within_both_limits_go_to_price_variance(client, w):
    po = received(client, w)
    r = bill(client, w, po, steel=("100", "10.20"), bolt=("400", "0.98"))   # +2% (20.00) and -2% (8.00): the limits
    assert r.status_code == 201, r.text
    assert (r.json()["status"], r.json()["value"], r.json()["variance"]) == ("posted", "1412.00", "12.00")
    b = balances(client, w["h"])
    assert (b["2200"], b["2000"], b["5100"]) == (0, -1412, 12)          # paying more than received: an expense
    cheaper = received(client, w, bolt="1", got={"steel": "100"})
    r = bill(client, w, cheaper, ref="INV-002", steel=("100", "9.80"))
    assert (r.json()["status"], r.json()["variance"]) == ("posted", "-20.00")
    b = balances(client, w["h"])
    assert (b["2200"], b["2000"], b["5100"], b["1200"]) == (0, -2392, -8, 2400)   # inventory stays at the PO price


@pytest.mark.parametrize("qty, po_price, bill_price, held_for", [
    ("10", "10", "10.21", ["price_pct"]),                     # 2.1% over, 2.10 in all
    ("10", "10", "9.79", ["price_pct"]),                      # 2.1% under
    ("1000", "100", "101", ["price_amount"]),                 # 1%, but 1000.00 in all
    ("1000", "100", "90", ["price_pct", "price_amount"]),
    ("1000", "25", "25.50", []),                              # exactly 2% and exactly 500.00: posts
])
def test_a_bill_line_beyond_either_limit_holds_the_whole_bill(client, w, qty, po_price, bill_price, held_for):
    po = received(client, w, steel=qty, price=po_price)
    counts, before = posting_counts(), balances(client, w["h"])
    r = bill(client, w, po, steel=(qty, bill_price), bolt=("400", "1"))
    assert r.status_code == 201, r.text
    got = r.json()
    assert [l["held_for"] for l in got["lines"]] == [held_for, []]
    if not held_for:
        assert got["status"] == "posted"
        return
    assert (got["status"], got["variance"], got["posting_date"], [l["grni_value"] for l in got["lines"]]) == \
        ("held", None, None, [None, None])
    assert posting_counts() == counts and balances(client, w["h"]) == before    # nothing posted
    now = fresh(client, w, po)
    assert (now["billed"], [l["billed_qty"] for l in now["lines"]]) == ("0.00", [f"{qty}.0000", "400.0000"])
    detail = refused(bill(client, w, po, ref="INV-002", bolt=("1", "1")), 409, NOT_BILLABLE)   # held: taken
    assert detail["billable"] == "0.0000"
    assert refused(pay(client, w, po, "1"), 409, "Payment must be positive and not exceed the amount due") == \
        {"due": "0.00"}


def test_the_company_sets_the_limits(client, w):
    po = received(client, w)
    assert bill(client, w, po, steel=("10", "10.40")).json()["status"] == "held"          # 4% over the default 2%
    assert client.patch("/company/settings", headers=w["h"], json={"bill_price_tolerance_pct": "5"}).status_code == 200
    assert bill(client, w, po, ref="INV-002", steel=("10", "10.40")).json()["status"] == "posted"
    assert client.patch("/company/settings", headers=w["h"], json={"bill_price_tolerance_amount": "0"}).status_code == 200
    assert bill(client, w, po, ref="INV-003", steel=("10", "10.01")).json()["status"] == "held"  # 0.10 over 0
    assert bill(client, w, po, ref="INV-004", steel=("10", "10")).json()["status"] == "posted"   # no difference


def test_a_bill_never_exceeds_the_received_unbilled_quantity(client, w):
    po = received(client, w, got={"steel": "60"})          # ordered 100 steel and 400 bolts; received 60 steel
    steel, bolt = (l["id"] for l in po["lines"])
    counts = posting_counts()
    assert refused(bill(client, w, po, ref="A", steel=("60.0001", "10")), 409, NOT_BILLABLE) == \
        {"line_id": steel, "billable": "60.0000"}
    assert refused(bill(client, w, po, ref="A", bolt=("1", "1")), 409, NOT_BILLABLE) == {"line_id": bolt, "billable": "0.0000"}
    assert posting_counts() == counts
    assert bill(client, w, po, ref="A", steel=("40", "10")).status_code == 201
    assert refused(bill(client, w, po, ref="B", steel=("20.0001", "10")), 409, NOT_BILLABLE)["billable"] == "20.0000"
    assert bill(client, w, po, ref="B", steel=("20", "10")).status_code == 201
    counts = posting_counts()
    assert refused(bill(client, w, po, ref="C", steel=("0.0001", "10")), 409, NOT_BILLABLE)["billable"] == "0.0000"
    receive(client, w, po, steel="40")                      # more received: billable again
    assert bill(client, w, po, ref="C", steel=("40", "10")).status_code == 201
    assert fresh(client, w, po)["billed"] == "1000.00"
    unreceived = received(client, w, got={})
    refused(bill(client, w, unreceived, ref="D", steel=("1", "10")), 409, NOT_BILLABLE)
    path, body = f"/purchase-orders/{po['id']}/bills", {"vendor_ref": "E", "bill_date": TODAY}
    r = client.post(path, headers=w["h"], json={**body, "lines": [{"line_id": unreceived["lines"][0]["id"], "qty": "1",
                                                                     "unit_price": "10"}]})
    assert refused(r, 422, f"Line {unreceived['lines'][0]['id']} is not on this PO") is None
    r = client.post(path, headers=w["h"], json={**body, "lines": [{"line_id": steel, "qty": "1", "unit_price": "10"}] * 2})
    assert refused(r, 422, "A PO line can be billed only once per bill") == {"line_id": steel}
    for bad in ([], [{"line_id": steel, "qty": "0", "unit_price": "10"}], [{"line_id": steel, "qty": "1", "unit_price": "-1"}],
                [{"line_id": steel, "qty": "1", "unit_price": "1.001"}]):
        assert client.post(path, headers=w["h"], json={**body, "lines": bad}).status_code == 422


def test_the_same_supplier_invoice_is_recorded_once(client, w):
    a, b = received(client, w), received(client, w)
    first = bill(client, w, a, ref="INV-001", steel=("10", "10")).json()
    counts = posting_counts()
    for ref in ("INV-001", "inv 001", "INV001", "i.n/v 0-01", " Inv-001 "):
        assert refused(bill(client, w, b, ref=ref, steel=("10", "10")), 409, DUPLICATE) == \
            {"bill_id": first["id"], "number": first["number"]}, ref
    assert posting_counts() == counts
    other = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Other Steel", "state_code": "27"}).json()["id"]
    elsewhere = received(client, w, vendor=other)
    r = bill(client, w, elsewhere, ref="INV-001", steel=("10", "10"))           # another supplier's INV-001
    assert r.status_code == 201 and r.json()["vendor_ref"] == "INV-001"
    assert bill(client, w, b, ref="INV/001/A", steel=("10", "10")).status_code == 201
    for ref in ("", "x" * 51):
        assert bill(client, w, b, ref=ref, steel=("1", "10")).status_code == 422
    for ref in (" ", "-./", " - / . "):
        refused(bill(client, w, b, ref=ref, steel=("1", "10")), 422, "A supplier invoice number needs a letter or a digit")


def test_a_bill_has_its_supplier_date_and_a_due_date(client, w):
    slow = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Slow Pay",
                                                           "payment_terms_days": 45, "state_code": "27"}).json()["id"]
    po = received(client, w, vendor=slow)
    got = bill(client, w, po, ref="S1", bill_date="2026-12-01", steel=("10", "10")).json()
    assert (got["bill_date"], got["due_date"], got["posting_date"]) == ("2026-12-01", "2027-01-15", TODAY)
    ids = {l["item_id"]: l["id"] for l in po["lines"]}
    path = f"/purchase-orders/{po['id']}/bills"

    def post(ref="S2", **body):
        return client.post(path, headers=w["h"], json={"vendor_ref": ref, "lines": [
            {"line_id": ids[w["steel"]], "qty": "1", "unit_price": "10"}], **body})
    assert post(bill_date="2026-12-01", due_date="2026-12-01").json()["due_date"] == "2026-12-01"
    counts = posting_counts()
    refused(post(bill_date="2026-12-02", due_date="2026-12-01"), 422, "The due date cannot be before the bill date")
    assert refused(post(bill_date="2026-12-14"), 422, "The bill date cannot be in the future") == {"today": TODAY}
    for bad in ({}, {"bill_date": None}, {"bill_date": "2026-02-30"}, {"bill_date": "2026-12-01", "due_date": "soon"}):
        assert post(**bad).status_code == 422, bad
    assert posting_counts() == counts
    assert post("S3", bill_date="2025-01-15").json()["due_date"] == "2025-03-01"   # an old invoice is still a bill


def test_payments_are_limited_to_the_billed_unpaid_amount(client, w):
    po = received(client, w)                                # 1400.00 received, nothing billed
    too_much = "Payment must be positive and not exceed the amount due"
    assert refused(pay(client, w, po, "1"), 409, too_much) == {"due": "0.00"}
    assert bill(client, w, po, steel=("50", "10")).status_code == 201
    assert refused(pay(client, w, po, "500.01"), 409, too_much) == {"due": "500.00"}
    assert pay(client, w, po, "500").status_code == 200
    b = balances(client, w["h"])
    assert (b["2000"], b["2200"], b["1000"]) == (0, -900, -500)
    assert bill(client, w, po, ref="INV-002", steel=("50", "20")).json()["status"] == "held"   # not payable yet
    assert refused(pay(client, w, po, "0.01"), 409, too_much) == {"due": "0.00"}


def test_finance_enters_bills_and_buyers_read_them(client, w):
    po = received(client, w)
    for role in ("purchaser", "warehouse", "approver", "sales"):
        h = user(client, w, f"{role}@acme.com", role)
        assert bill(client, w, po, h=h, steel=("1", "10")).status_code == 403, role
        assert client.get(f"/purchase-orders/{po['id']}/bills", headers=h).status_code == (403 if role == "sales" else 200)
    acct = user(client, w, "acct@acme.com", "accountant")
    r = bill(client, w, po, h=acct, steel=("1", "10"))
    assert r.status_code == 201 and r.json()["created_by"] == me(client, acct)
    outsider = signup(client, "Other Co", "boss@other.com")
    assert bill(client, w, po, h=outsider, ref="X", steel=("1", "10")).status_code == 404
    assert client.get(f"/purchase-orders/{po['id']}/bills", headers=outsider).status_code == 404


def test_entering_a_bill_is_idempotent(client, w):
    po = received(client, w)
    ids = {l["item_id"]: l["id"] for l in po["lines"]}
    body = {"vendor_ref": "INV-9", "bill_date": TODAY, "lines": [{"line_id": ids[w["steel"]], "qty": "10", "unit_price": "10"}]}
    h, path = {**w["h"], "Idempotency-Key": "bill-1"}, f"/purchase-orders/{po['id']}/bills"
    a, b = client.post(path, headers=h, json=body), client.post(path, headers=h, json=body)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert len(client.get(path, headers=w["h"]).json()) == 1 and fresh(client, w, po)["billed"] == "100.00"
    refused(client.post(path, headers=h, json={**body, "vendor_ref": "INV-10"}), 422,
            "Idempotency-Key was already used for a different request")


def test_a_receipt_whose_quantity_is_billed_is_not_reversed(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    po = received(client, w, got={"steel": "60"})
    receive(client, w, po, steel="40")
    first, second = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    assert bill(client, w, po, steel=("50", "10")).status_code == 201
    reverse = lambda g: client.post(f"/purchase-orders/{po['id']}/receipts/{g['id']}/reverse", headers=acct,
                                    json={"reason": "wrong delivery"})
    assert reverse(second).status_code == 200              # 60 received, 50 billed
    counts = posting_counts()
    assert refused(reverse(first), 409, "Reverse the supplier bills first") == \
        {"line_id": po["lines"][0]["id"], "billed": "50.0000", "received_after": "0.0000"}
    assert posting_counts() == counts
    b = balances(client, w["h"])
    assert (b["1200"], b["2200"], b["2000"]) == (600, -100, -500)


# ---- held bills: approved (then posted) or rejected, by purchase.approve
def held(client, w, po=None, ref="INV-H", h=None):
    """A bill held for approval: all 100 steel at 10.50, 5% over the PO price. (po, bill)."""
    po = po or received(client, w)
    r = bill(client, w, po, ref=ref, h=h, steel=("100", "10.50"))
    assert r.status_code == 201 and r.json()["status"] == "held", r.text
    return po, r.json()


def decide(client, h, po, b, action, **body):
    return client.post(f"/purchase-orders/{po['id']}/bills/{b['id']}/{action}", headers=h, json=body or None)


def audited(client, h, action):
    return [a for a in client.get("/reports/audit", headers=h, params={"limit": 500}).json() if a["action"] == action]


def test_an_approved_bill_posts_its_whole_difference_to_price_variance(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    approver = user(client, w, "boss@acme.com", "approver")
    po, b = held(client, w, h=acct)
    r = decide(client, approver, po, b, "approve")
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["status"], got["value"], got["variance"], got["posting_date"], got["approved_by"], got["created_by"]) == \
        ("posted", "1050.00", "50.00", TODAY, me(client, approver), me(client, acct))
    assert [(l["grni_value"], l["held_for"]) for l in got["lines"]] == [("1000.00", ["price_pct"])]   # why it was held
    b2 = balances(client, w["h"])
    assert (b2["2200"], b2["2000"], b2["5100"]) == (-400, -1050, 50)                  # the bolts are not billed yet
    assert pay(client, w, po, "1050").status_code == 200
    [a] = audited(client, w["h"], "approve_bill")
    assert a["detail"] == {"bill_id": b["id"], "number": b["number"], "value": "1050.00", "variance": "50.00",
                           "posting_date": TODAY}
    refused(decide(client, approver, po, b, "approve"), 409, "Only a held bill can be approved (this one is posted)")
    refused(decide(client, approver, po, b, "reject", reason="too late"), 409,
            "Only a held bill can be rejected (this one is posted)")


def test_a_rejected_bill_posts_nothing_and_frees_its_quantity_and_number(client, w):
    approver = user(client, w, "boss@acme.com", "approver")
    po, b = held(client, w)
    counts = posting_counts()
    for body in ({}, {"reason": "no"}, {"reason": "x" * 501}):
        assert decide(client, approver, po, b, "reject", **body).status_code == 422
    r = decide(client, approver, po, b, "reject", reason="price not agreed")
    assert (r.status_code, r.json()["status"], r.json()["approved_by"]) == (200, "rejected", None)
    assert posting_counts() == counts
    now = fresh(client, w, po)
    assert (now["billed"], now["lines"][0]["billed_qty"]) == ("0.00", "0.0000")
    [a] = audited(client, w["h"], "reject_bill")
    assert a["detail"] == {"bill_id": b["id"], "number": b["number"], "reason": "price not agreed"}
    refused(decide(client, approver, po, b, "approve"), 409, "Only a held bill can be approved (this one is rejected)")
    again = bill(client, w, po, ref="inv h", steel=("100", "10"))      # corrected: same number, the PO's price
    assert (again.status_code, again.json()["status"]) == (201, "posted")


def test_only_approvers_decide_and_never_on_their_own_bill_unless_admin(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    po, b = held(client, w, h=acct)
    for role in ("purchaser", "warehouse", "sales"):
        h = user(client, w, f"{role}@acme.com", role)
        assert decide(client, h, po, b, "approve").status_code == 403, role
        assert decide(client, h, po, b, "reject", reason="not mine").status_code == 403, role
    assert decide(client, acct, po, b, "approve").status_code == 403         # accountants enter bills, not approve
    from app.core.db import engine
    with engine.begin() as c:                                               # the bill's author becomes an approver
        c.execute(sa.text("UPDATE users SET role = 'approver' WHERE email = 'acct@acme.com'"))
    acct = login(client, "acct@acme.com")
    refused(decide(client, acct, po, b, "approve"), 403, "You cannot approve your own bill")
    assert fresh(client, w, po)["billed"] == "0.00"
    approver = user(client, w, "boss@acme.com", "approver")
    assert decide(client, approver, po, b, "approve").status_code == 200
    mine, own = held(client, w, ref="INV-ADMIN")                             # an admin approves their own
    assert decide(client, w["h"], mine, own, "approve").status_code == 200


def test_a_bill_is_decided_only_from_its_own_po(client, w):
    approver = user(client, w, "boss@acme.com", "approver")
    po, b = held(client, w)
    other = received(client, w)
    for wrong_po, wrong_bill in ((other, b), (po, {"id": 10 ** 9})):
        refused(decide(client, approver, wrong_po, wrong_bill, "approve"), 404, "Bill not found")
        refused(decide(client, approver, wrong_po, wrong_bill, "reject", reason="wrong po"), 404, "Bill not found")
    outsider = signup(client, "Other Co", "boss@other.com")
    assert decide(client, outsider, po, b, "approve").status_code == 404
    assert fresh(client, w, po)["billed"] == "0.00"


def test_approving_a_bill_is_idempotent(client, w):
    approver = user(client, w, "boss@acme.com", "approver")
    po, b = held(client, w)
    h, path = {**approver, "Idempotency-Key": "approve-1"}, f"/purchase-orders/{po['id']}/bills/{b['id']}/approve"
    first, again = client.post(path, headers=h), client.post(path, headers=h)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert fresh(client, w, po)["billed"] == "1050.00"
    refused(client.post(path, headers=h, json={"posting_date": TODAY}), 422,
            "Idempotency-Key was already used for a different request")


@pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL: row locks")
def test_a_bill_approved_by_many_at_once_posts_once(client, w):
    from concurrent.futures import ThreadPoolExecutor
    approver = user(client, w, "boss@acme.com", "approver")
    po, b = held(client, w)
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(decide, client, approver, po, b, "approve")
                                                        for _ in range(8)])
    assert codes == [200] + [409] * 7
    assert fresh(client, w, po)["billed"] == "1050.00" and balances(client, w["h"])["2000"] == -1050


# ---- a posted bill reversed (posting.reverse, as every reversal: roadmap 0.2.6)
def reverse_bill(client, h, po, b, **body):
    return client.post(f"/purchase-orders/{po['id']}/bills/{b['id']}/reverse", headers=h,
                       json={"reason": "wrong invoice", **body})


def test_reversing_a_bill_puts_grni_payables_and_variance_back_exactly(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    po = received(client, w)
    before = balances(client, w["h"])
    b = bill(client, w, po, steel=("100", "10.20"), bolt=("400", "0.98")).json()    # variance 12.00
    r = reverse_bill(client, acct, po, b)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "reversed"
    assert balances(client, w["h"]) == before
    now = fresh(client, w, po)
    assert (now["billed"], [l["billed_qty"] for l in now["lines"]]) == ("0.00", ["0.0000", "0.0000"])
    [a] = audited(client, w["h"], "reverse_bill")
    assert a["detail"] == {"bill_id": b["id"], "number": b["number"], "reason": "wrong invoice", "value": "1412.00",
                           "posting_date": TODAY}
    counts = posting_counts()
    refused(reverse_bill(client, acct, po, b), 409, "Already reversed")
    assert posting_counts() == counts
    again = bill(client, w, po, ref="INV-001", steel=("100", "10"), bolt=("400", "1"))   # its number and quantity are free
    assert (again.status_code, again.json()["status"]) == (201, "posted")
    b2 = balances(client, w["h"])
    assert (b2["2200"], b2["2000"], b2["5100"]) == (0, -1400, 0)


def test_only_a_posted_bill_is_reversed_and_after_its_payments(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    approver = user(client, w, "boss@acme.com", "approver")
    po, waiting = held(client, w)
    refused(reverse_bill(client, acct, po, waiting), 409, "Only a posted bill can be reversed (this one is held)")
    assert decide(client, approver, po, waiting, "reject", reason="price not agreed").status_code == 200
    refused(reverse_bill(client, acct, po, waiting), 409, "Only a posted bill can be reversed (this one is rejected)")
    first = bill(client, w, po, ref="A", steel=("50", "10")).json()                 # 500.00
    second = bill(client, w, po, ref="B", steel=("50", "10")).json()                # 500.00
    assert pay(client, w, po, "600").status_code == 200                            # A in full, 100 of B (1.10)
    counts = posting_counts()
    assert refused(reverse_bill(client, acct, po, first), 409, "Reverse the supplier payments first") == \
        {"bill_id": first["id"], "paid": "500.00"}
    assert posting_counts() == counts
    [p] = client.get(f"/purchase-orders/{po['id']}/payments", headers=w["h"]).json()
    assert client.post(f"/purchase-orders/{po['id']}/payments/{p['id']}/reverse", headers=acct,
                       json={"reason": "paid in error"}).status_code == 200
    assert pay(client, w, po, "500").status_code == 200                            # bill A, the oldest
    refused(reverse_bill(client, acct, po, first), 409, "Reverse the supplier payments first")   # per bill
    assert reverse_bill(client, acct, po, second).status_code == 200                # nothing paid on it
    for wrong_po, wrong_bill in ((received(client, w), second), (po, {"id": 10 ** 9})):
        refused(reverse_bill(client, acct, wrong_po, wrong_bill), 404, "Bill not found")
    outsider = signup(client, "Other Co", "boss@other.com")
    assert reverse_bill(client, outsider, po, first).status_code == 404


def test_who_entered_or_approved_a_bill_does_not_reverse_it(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    colleague = user(client, w, "acct2@acme.com", "accountant")
    po = received(client, w)
    mine = bill(client, w, po, h=acct, ref="A", steel=("10", "10")).json()
    for role in ("purchaser", "approver", "warehouse", "sales"):
        assert reverse_bill(client, user(client, w, f"{role}@acme.com", role), po, mine).status_code == 403, role
    refused(reverse_bill(client, acct, po, mine), 403, "You cannot reverse your own posting")
    assert reverse_bill(client, colleague, po, mine).status_code == 200
    _, approved = held(client, w, po=po, ref="B", h=colleague)
    approver = login(client, "approver@acme.com")
    assert decide(client, approver, po, approved, "approve").status_code == 200
    from app.core.db import engine
    with engine.begin() as c:                                               # its approver becomes an accountant
        c.execute(sa.text("UPDATE users SET role = 'accountant' WHERE email = 'approver@acme.com'"))
    refused(reverse_bill(client, login(client, "approver@acme.com"), po, approved), 403,
            "You cannot reverse your own posting")
    refused(reverse_bill(client, colleague, po, approved), 403, "You cannot reverse your own posting")   # entered it
    assert reverse_bill(client, acct, po, approved).status_code == 200
    own = bill(client, w, po, ref="C", steel=("10", "10")).json()             # an admin reverses their own
    assert reverse_bill(client, w["h"], po, own).status_code == 200


def test_a_bill_reversal_is_dated_like_a_posting_and_idempotent(client, w):
    acct = user(client, w, "acct@acme.com", "accountant")
    po = received(client, w)
    b = bill(client, w, po, steel=("10", "10")).json()
    refused(reverse_bill(client, acct, po, b, posting_date="2026-12-14"), 422, "Posting date cannot be in the future")
    assert refused(reverse_bill(client, acct, po, b, posting_date="2026-12-12"), 409,
                   "This document already has a later posting") == {"last_posting_date": TODAY}
    h = {**acct, "Idempotency-Key": "reverse-bill-1"}
    first, again = reverse_bill(client, h, po, b), reverse_bill(client, h, po, b)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert len(audited(client, w["h"], "reverse_bill")) == 1
    for body in ({"reason": "no"}, {"reason": None}):
        assert client.post(f"/purchase-orders/{po['id']}/bills/{b['id']}/reverse", headers=acct, json=body).status_code == 422


# ---- receipts posted before bills existed (Dr Inventory / Cr AP)
def _migration(pattern: str):
    path = next(Path(__file__).parents[2].glob(f"alembic/versions/{pattern}"))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def cut_over():
    """The migration's statements that count everything received so far as billed (run on the test's database), then
    the 1.10 migration's: what that left payable becomes the PO's "received before bills" document."""
    from app.core.db import engine
    with engine.begin() as c:
        for statement in _migration("*_supplier_bills_and_grni.py").CUT_OVER:
            c.execute(sa.text(statement))
        _migration("*_supplier_payments.py").before_bills_balances(c)


@pytest.fixture
def before_bills(monkeypatch):
    """receive_old(client, w, po, **qty): a receipt as the code before 0.2.7 posted it (Cr AP), then the migration."""
    from app.modules.procurement import service as procurement

    def receive_old(client, w, po, **qty):
        with monkeypatch.context() as m:
            m.setattr(procurement, "GRNI", "2000")
            receive(client, w, po, **qty)
        cut_over()
    return receive_old


def test_receipts_from_before_bills_stay_payable_as_before(client, w, before_bills):
    acct = user(client, w, "acct@acme.com", "accountant")
    po = received(client, w, got={})
    before_bills(client, w, po, steel="60", bolt="400")      # 1000.00 owed in AP, as before
    b = balances(client, w["h"])
    assert (b["2000"], b["2200"]) == (-1000, 0)
    now = fresh(client, w, po)
    assert (now["billed"], [l["billed_qty"] for l in now["lines"]]) == ("1000.00", ["60.0000", "400.0000"])
    refused(bill(client, w, po, steel=("1", "10")), 409, NOT_BILLABLE)   # nothing to bill: already payable
    receive(client, w, po, steel="40")                      # received after the change: owed through GRNI
    assert bill(client, w, po, steel=("40", "10")).status_code == 201
    assert refused(pay(client, w, po, "1400.01"), 409, "Payment must be positive and not exceed the amount due") == \
        {"due": "1400.00"}
    assert pay(client, w, po, "1400").status_code == 200
    b = balances(client, w["h"])
    assert (b["2000"], b["2200"], b["1200"]) == (0, 0, 1400)


def test_receipts_from_before_bills_count_as_billed_in_the_cycle(client, w, before_bills):
    """They were payable at receipt (the migration counts them as billed), so the PO's cycle goes on to payment."""
    po = received(client, w, got={})
    before_bills(client, w, po, steel="60")
    assert fresh(client, w, po)["cycle"] == "partly_billed"            # 40 steel and the bolts still to come
    before_bills(client, w, po, steel="40", bolt="400")
    assert fresh(client, w, po)["cycle"] == "billed"
    assert pay(client, w, po, "100").json()["cycle"] == "partly_paid"
    assert pay(client, w, po, "1300").json()["cycle"] == "paid"


def test_a_receipt_from_before_bills_is_reversed_after_its_payments(client, w, before_bills):
    acct = user(client, w, "acct@acme.com", "accountant")
    po = received(client, w, got={})
    before_bills(client, w, po, steel="60")
    [old] = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    assert old["payable_at_receipt"] is True
    assert pay(client, w, po, "100").status_code == 200
    reverse = lambda: client.post(f"/purchase-orders/{po['id']}/receipts/{old['id']}/reverse", headers=acct,
                                  json={"reason": "wrong delivery"})
    assert refused(reverse(), 409, "Reverse the supplier payments first") == {"paid": "100.00", "payable_after": "0.00"}
    [p] = client.get(f"/purchase-orders/{po['id']}/payments", headers=w["h"]).json()
    assert client.post(f"/purchase-orders/{po['id']}/payments/{p['id']}/reverse", headers=acct,
                       json={"reason": "paid in error"}).status_code == 200
    r = reverse()
    assert r.status_code == 200, r.text
    assert (r.json()["billed"], r.json()["lines"][0]["billed_qty"], r.json()["lines"][0]["received_qty"]) == \
        ("0.00", "0.0000", "0.0000")
    b = balances(client, w["h"])
    assert (b["1200"], b["2000"], b["2200"], b["1000"]) == (0, 0, 0, 0)


# ---- the GRNI report: received and not billed, per vendor, PO and line
def grni(client, h):
    r = client.get("/reports/grni", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_grni_report_lists_what_is_received_and_not_billed_and_equals_the_account(client, w, before_bills):
    acct = user(client, w, "acct@acme.com", "accountant")
    approver = user(client, w, "boss@acme.com", "approver")
    old = received(client, w, got={})
    before_bills(client, w, old, steel="7")                 # credited AP before bills: not in GRNI
    assert grni(client, w["h"]) == {"lines": [], "total": "0.00", "account_balance": "0.00"}
    other = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Other Steel", "state_code": "27"}).json()["id"]
    a = received(client, w, got={"steel": "30", "bolt": "400"})
    receive(client, w, a, steel="30")
    assert bill(client, w, a, ref="A1", steel=("40", "10.20"), bolt=("400", "1")).json()["status"] == "posted"
    b = received(client, w, got={"steel": "10"})
    held_bill = bill(client, w, b, ref="B1", steel=("10", "10.50")).json()      # held: clears nothing yet
    c = received(client, w, vendor=other, price="12", got={"steel": "5"})
    receive(client, w, c, steel="5")
    second = client.get(f"/purchase-orders/{c['id']}/receipts", headers=w["h"]).json()[-1]
    assert client.post(f"/purchase-orders/{c['id']}/receipts/{second['id']}/reverse", headers=acct,
                       json={"reason": "counted twice"}).status_code == 200
    d = received(client, w, vendor=other, got={"steel": "10"})
    assert reverse_bill(client, acct, d, bill(client, w, d, ref="D1", steel=("10", "10")).json()).status_code == 200
    e = received(client, w, steel="3", bolt="1", price="3.33", got={"steel": "1"})
    receive(client, w, e, steel="1")
    receive(client, w, e, steel="1")                        # 3 receipts of 3.33: 9.99 in GRNI
    assert bill(client, w, e, ref="E1", steel=("2", "3.33")).json()["status"] == "posted"   # clears 6.66
    line = lambda po, vendor, name, qty, value: {
        "vendor_id": vendor, "vendor": name, "po_id": po["id"], "po_number": po["number"],
        "po_line_id": po["lines"][0]["id"], "item_id": w["steel"], "qty": qty, "value": value}
    report = grni(client, acct)
    assert report["lines"] == [line(c, other, "Other Steel", "5.0000", "60.00"),
                               line(d, other, "Other Steel", "10.0000", "100.00"),
                               line(a, w["vendor"], "SteelCo", "20.0000", "200.00"),
                               line(b, w["vendor"], "SteelCo", "10.0000", "100.00"),
                               line(e, w["vendor"], "SteelCo", "1.0000", "3.33")]
    assert report["total"] == report["account_balance"] == "463.33"
    assert -balances(client, w["h"])["2200"] == D("463.33")
    assert decide(client, approver, b, held_bill, "approve").status_code == 200
    assert bill(client, w, e, ref="E2", steel=("1", "3.33")).status_code == 201    # the last one clears what is left
    report = grni(client, acct)
    assert [(l["po_id"], l["value"]) for l in report["lines"]] == [(c["id"], "60.00"), (d["id"], "100.00"), (a["id"], "200.00")]
    assert report["total"] == report["account_balance"] == "360.00" and -balances(client, w["h"])["2200"] == 360


def test_the_grni_report_is_for_finance_of_its_own_company(client, w):
    received(client, w)
    for role in ("purchaser", "approver", "warehouse", "sales"):
        assert client.get("/reports/grni", headers=user(client, w, f"{role}@acme.com", role)).status_code == 403, role
    assert grni(client, w["h"])["total"] == "1400.00"
    assert grni(client, signup(client, "Other Co", "boss@other.com")) == \
        {"lines": [], "total": "0.00", "account_balance": "0.00"}


# ---- the payables list (roadmap 0.2.8): what is owed to suppliers, per bill, oldest due first
def payables(client, h):
    r = client.get("/reports/payables", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_payables_list_open_bills_oldest_due_paid_first_and_equal_the_account(client, w, before_bills):
    acct = user(client, w, "acct@acme.com", "accountant")
    slow = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Slow Steel",
                                                          "payment_terms_days": 45, "state_code": "27"}).json()["id"]
    a = received(client, w, got={})
    before_bills(client, w, a, steel="60")                      # 600.00 payable from before bills, due 12 Jan
    receive(client, w, a, steel="40")
    a_bill = bill(client, w, a, ref="A-1", bill_date="2026-11-20", steel=("40", "10")).json()   # 400.00, due 20 Dec
    assert pay(client, w, a, "500").status_code == 200          # the bill (due first) in full, then 100 of the rest
    b = received(client, w, vendor=slow)
    b1 = bill(client, w, b, ref="B-1", bill_date="2026-12-01", steel=("100", "10")).json()      # due 15 Jan (45 days)
    b2 = client.post(f"/purchase-orders/{b['id']}/bills", headers=w["h"], json={
        "vendor_ref": "B-2", "bill_date": "2026-12-05", "due_date": "2026-12-10",
        "lines": [{"line_id": b["lines"][1]["id"], "qty": "400", "unit_price": "1"}]}).json()  # 400.00, 3 days late
    c = received(client, w)
    gone = bill(client, w, c, ref="C-1", steel=("100", "10")).json()
    assert client.post(f"/purchase-orders/{c['id']}/bills/{gone['id']}/reverse", headers=acct,
                       json={"reason": "wrong supplier"}).status_code == 200
    held(client, w, po=c, ref="C-2")                            # held: not owed yet
    d = received(client, w, got={"steel": "20"})
    d_bill = bill(client, w, d, ref="D-1", steel=("20", "10")).json()
    assert pay(client, w, d, "200").status_code == 200          # paid in full ...
    [p] = client.get(f"/purchase-orders/{d['id']}/payments", headers=w["h"]).json()
    assert client.post(f"/purchase-orders/{d['id']}/payments/{p['id']}/reverse", headers=acct,
                       json={"reason": "bounced"}).status_code == 200   # ... and owed again
    e = received(client, w, got={"steel": "10"})
    bill(client, w, e, ref="E-1", steel=("10", "10"))
    assert pay(client, w, e, "100").status_code == 200          # paid: not listed
    row = lambda po, vendor, name, kind, b_, date, due, late, amount, paid, open_: {
        "vendor_id": vendor, "vendor": name, "po_id": po["id"], "po_number": po["number"], "kind": kind,
        "bill_id": b_ and b_["id"], "number": b_ and b_["number"], "vendor_ref": b_ and b_["vendor_ref"],
        "date": date, "due_date": due, "days_overdue": late, "amount": amount, "debited": "0.00", "paid": paid,
        "open": open_, "payment_status": "unpaid" if paid == "0.00" else "partly_paid"}
    report = payables(client, acct)
    assert report["lines"] == [
        row(b, slow, "Slow Steel", "bill", b2, "2026-12-05", "2026-12-10", 3, "400.00", "0.00", "400.00"),
        row(a, w["vendor"], "SteelCo", "received_before_bills", None, TODAY, "2027-01-12", 0, "600.00", "100.00", "500.00"),
        row(d, w["vendor"], "SteelCo", "bill", d_bill, TODAY, "2027-01-12", 0, "200.00", "0.00", "200.00"),   # same due: by PO
        row(b, slow, "Slow Steel", "bill", b1, "2026-12-01", "2027-01-15", 0, "1000.00", "0.00", "1000.00")]
    assert a_bill["due_date"] == "2026-12-20"                   # paid first, so not listed
    assert report["total"] == report["account_balance"] == "2100.00"
    assert -balances(client, w["h"])["2000"] == D("2100.00")


def test_payables_are_for_finance_of_their_own_company(client, w):
    po = received(client, w)
    bill(client, w, po, steel=("100", "10"), bolt=("400", "1"))
    for role in ("purchaser", "approver", "warehouse", "sales"):
        assert client.get("/reports/payables", headers=user(client, w, f"{role}@acme.com", role)).status_code == 403
    assert payables(client, w["h"])["total"] == "1400.00"
    assert payables(client, signup(client, "Other Co", "boss@other.com")) == \
        {"lines": [], "total": "0.00", "account_balance": "0.00"}


# ---- the approvers' queue: held bills of every PO (roadmap 0.2.8)
def test_the_approvers_queue_lists_held_bills_of_every_po(client, w):
    approver = user(client, w, "boss@acme.com", "approver")
    first_po, first = held(client, w, ref="H-1")
    second_po, second = held(client, w, ref="H-2")
    bill(client, w, received(client, w), ref="P-1", steel=("100", "10"))      # posted
    queue = client.get("/supplier-bills", headers=approver, params={"status": "held"})
    assert queue.status_code == 200, queue.text
    assert [(b["id"], b["status"], b["po_number"], b["vendor"], b["vendor_ref"]) for b in queue.json()] == [
        (second["id"], "held", second_po["number"], "SteelCo", "H-2"), (first["id"], "held", first_po["number"], "SteelCo", "H-1")]
    assert queue.json()[0]["lines"][0]["held_for"] == ["price_pct"]
    assert [b["vendor_ref"] for b in client.get("/supplier-bills", headers=w["h"]).json()] == ["P-1", "H-2", "H-1"]
    assert [b["vendor_ref"] for b in client.get("/supplier-bills", headers=w["h"], params={"limit": 1, "offset": 1}).json()] == ["H-2"]
    for bad in ({"status": "paid"}, {"limit": 0}):
        assert client.get("/supplier-bills", headers=approver, params=bad).status_code == 422, bad
    assert client.get("/supplier-bills", headers=user(client, w, "sales@acme.com", "sales")).status_code == 403
    assert client.get("/supplier-bills", headers=user(client, w, "buyer@acme.com", "purchaser")).status_code == 200
    assert client.get("/supplier-bills", headers=signup(client, "Other Co", "boss@other.com")).json() == []
