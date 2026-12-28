"""Refunds of customer advances (roadmap 1.7, part of R28): money given back out of what a receipt keeps unallocated,
numbered RF-26-27-000001, posted Dr 2300 / Cr 1000 (REFUND, ref the receipt), never by the receipt's own author unless
an admin; a receipt with refunds is not reversed."""
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, assert_receipts_reconcile, posting_counts, signup, user

BACK = {"method": "bank", "reference": "NEFT-77", "reason": "order cancelled by the customer"}


@pytest.fixture
def shop(client, books_at):
    """A company on 2026-12-16 with a customer whose receipt of 500.00 (posted by the sales user) is all advance; an
    accountant, a second accountant and the sales user."""
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    w = {"h": h, "cust": client.post("/partners", headers=h, json={"kind": "customer", "name": "Mumbai Mart",
                                                                   "state_code": "27"}).json()["id"]}
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    w["acct2"] = user(client, w, "acct2@acme.com", "accountant")
    w["sales"] = user(client, w, "sales@acme.com", "sales")
    r = client.post("/receipts", headers=w["acct2"], json={"customer_id": w["cust"], "amount": "500", "method": "upi",
                                                           "allocations": []})
    assert r.status_code == 201, r.text
    w["rc"] = r.json()
    return w


def refund(client, w, amount, h=None, **extra):
    return client.post(f"/receipts/{w['rc']['id']}/refunds", headers=h or w["acct"], json={"amount": amount, **BACK, **extra})


def balances(client, w) -> dict:
    tb = client.get("/reports/trial-balance", headers=w["h"]).json()
    return {a["code"]: D(a["balance"]) for a in tb["accounts"] if D(a["balance"])}


def test_a_refund_gives_back_part_of_an_advance_then_the_rest(client, shop):
    w = shop
    r = refund(client, w, "200")
    assert r.status_code == 201, r.text
    got = r.json()
    assert (got["id"], got["amount"], got["unallocated"], got["refunded"], got["allocated"]) == \
           (w["rc"]["id"], "500.00", "300.00", "200.00", "0.00")
    me = client.get("/me", headers=w["acct"]).json()["id"]
    [f] = got["refunds"]
    assert {k: f[k] for k in ("number", "refund_date", "amount", "method", "reference", "reason", "created_by")} == \
           {"number": "RF-26-27-000001", "refund_date": "2026-12-16", "amount": "200.00", **BACK, "created_by": me}
    assert balances(client, w) == {"1000": D("300"), "2300": D("-300")}
    [e] = client.get("/reports/journals", headers=w["h"], params={"ref_type": "REFUND"}).json()
    assert (e["ref_id"], sorted((l["account"], l["debit"], l["credit"]) for l in e["lines"])) == \
           (w["rc"]["id"], [("1000", "0.00", "200.00"), ("2300", "200.00", "0.00")])
    adv = client.get("/reports/customer-advances", headers=w["h"]).json()
    assert adv["total"] == "300.00"
    assert refund(client, w, "300").json()["unallocated"] == "0.00"
    assert balances(client, w) == {}
    assert client.get("/reports/customer-advances", headers=w["h"]).json()["total"] == "0.00"
    [a] = [a for a in client.get("/reports/audit", headers=w["h"]).json() if a["action"] == "refund"][:1]
    assert a["entity"] == "customer_receipt" and a["detail"]["refund"] == "RF-26-27-000002"
    assert_receipts_reconcile()


def test_a_refund_never_exceeds_the_advance_and_a_refunded_receipt_is_not_reversed(client, shop):
    w = shop
    before = posting_counts()
    r = refund(client, w, "500.01")
    assert r.status_code == 409 and r.json() == {"error": "The refund exceeds the receipt's advance",
                                                 "detail": {"unallocated": "500.00"}}
    assert posting_counts() == before
    assert refund(client, w, "100").status_code == 201
    r = client.post(f"/receipts/{w['rc']['id']}/reverse", headers=w["acct"], json={"reason": "bounced"})
    assert r.status_code == 409 and r.json()["error"] == "This receipt has refunds"
    other = client.post("/receipts", headers=w["acct2"], json={"customer_id": w["cust"], "amount": "50", "method": "cash",
                                                               "allocations": []}).json()
    assert client.post(f"/receipts/{other['id']}/reverse", headers=w["acct"], json={"reason": "keyed twice"}).status_code == 200
    r = client.post(f"/receipts/{other['id']}/refunds", headers=w["acct"], json={"amount": "50", **BACK})
    assert r.status_code == 409 and r.json()["error"] == "This receipt is reversed"
    assert_receipts_reconcile()


def test_who_may_refund(client, shop):
    """finance.write, never one's own receipt unless an admin; another company's receipt is not found."""
    w = shop
    assert refund(client, w, "10", h=w["sales"]).status_code == 403                  # no finance.write
    r = refund(client, w, "10", h=w["acct2"])                                         # the receipt's own author
    assert r.status_code == 403 and r.json()["error"] == "You cannot refund a receipt you posted"
    other = signup(client, "Other Co", "boss@other.com")
    assert refund(client, w, "10", h=other).status_code == 404
    assert refund(client, w, "10", h=w["h"]).status_code == 201                      # an admin may
    own = client.post("/receipts", headers=w["h"], json={"customer_id": w["cust"], "amount": "20", "method": "cash",
                                                          "allocations": []}).json()
    assert client.post(f"/receipts/{own['id']}/refunds", headers=w["h"], json={"amount": "20", **BACK}).status_code == 201


def test_a_refund_is_dated_on_or_after_the_receipt_and_is_idempotent(client, shop):
    w = shop
    assert refund(client, w, "10", posting_date="2026-12-15").status_code == 409
    assert refund(client, w, "10", posting_date="2026-12-17").status_code == 422
    for bad in ({"amount": "0"}, {"amount": "-5"}, {"method": "other"}, {"reason": "x"}):
        r = client.post(f"/receipts/{w['rc']['id']}/refunds", headers=w["acct"], json={"amount": "10", **BACK, **bad})
        assert r.status_code == 422, bad
    key = {**w["acct"], "Idempotency-Key": "rf-1"}
    first, again = refund(client, w, "10", h=key), refund(client, w, "10", h=key)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert first.json()["refunded"] == "10.00"
    assert refund(client, w, "11", h=key).status_code == 422          # the key is bound to its body


def test_the_database_refuses_a_changed_refund_or_a_receipt_overspent(client, shop):
    if not ON_PG:
        pytest.skip("triggers are PostgreSQL's")
    w = shop
    assert refund(client, w, "100").status_code == 201
    from app.core.db import engine
    for sql in ("UPDATE customer_refunds SET amount = 1", "DELETE FROM customer_refunds",
                "UPDATE customer_receipts SET refunded = 0",
                "UPDATE customer_receipts SET refunded = 600",
                "INSERT INTO customer_refunds (tenant_id, number, receipt_id, customer_id, refund_date, amount, method, "
                "reason, entry_id, created_by, created_at) SELECT tenant_id, 'RF-X', receipt_id, customer_id, "
                "refund_date - 1, amount, method, reason, entry_id, created_by, created_at FROM customer_refunds"):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text(sql))
            c.commit()
