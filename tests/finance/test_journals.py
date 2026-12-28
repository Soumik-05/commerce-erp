"""GET /reports/journals (roadmap 0.2.8): the company's journal entries, newest first, each with its lines, who posted
it and the links between a reversal and its original; by date range and kind, paged; for finance (reports.read)."""
import pytest

from tests.conftest import bill_received, signup, user

REASON = {"reason": "paid in error"}


@pytest.fixture
def w(world, books_at):
    books_at("2026-12-13T06:30:00+00:00")
    return world


def journals(client, h, **params):
    r = client.get("/reports/journals", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def history(client, w):
    """A receipt (10 Dec), its bill (11 Dec) by the admin, a payment (12 Dec) by an accountant, and its reversal
    (13 Dec) by the admin. (accountant's headers, po, payment id)"""
    acct = user(client, w, "acct@acme.com", "accountant")
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "10", "unit_price": "10"}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={"warehouse_id": w["wh"],
        "posting_date": "2026-12-10", "lines": [{"line_id": po["lines"][0]["id"], "qty": "10"}]}).status_code == 200
    bill_received(client, w, po["id"], posting_date="2026-12-11")
    assert client.post(f"/purchase-orders/{po['id']}/payments", headers=acct,
                       json={"amount": "40", "posting_date": "2026-12-12"}).status_code == 200
    [payment] = client.get(f"/purchase-orders/{po['id']}/payments", headers=acct).json()
    assert client.post(f"/purchase-orders/{po['id']}/payments/{payment['id']}/reverse", headers=w["h"],
                       json=REASON).status_code == 200
    return acct, po, payment             # id: its journal entry; payment_id, number: its payment document (1.10)


def test_journals_are_newest_first_with_lines_authors_and_reversal_links(client, w):
    acct, po, payment = history(client, w)
    entries = journals(client, acct)
    assert [(e["posting_date"], e["ref_type"]) for e in entries] == [
        ("2026-12-13", "VENDOR_PAYMENT"), ("2026-12-12", "VENDOR_PAYMENT"), ("2026-12-11", "SUPPLIER_BILL"),
        ("2026-12-10", "PO_RECEIPT")]                  # a payment from the PO page is a payment document (1.10)
    reversal, paid = entries[0], entries[1]
    assert paid == {"id": payment["id"], "posting_date": "2026-12-12", "ref_type": "VENDOR_PAYMENT",
                    "ref_id": payment["payment_id"], "memo": f"Supplier payment {payment['number']}", "posted_by": "acct@acme.com", "reverses_id": None,
                    "reversed_by_id": reversal["id"], "lines": [
                        {"account": "2000", "name": "Accounts Payable", "debit": "40.00", "credit": "0.00"},
                        {"account": "1000", "name": "Cash", "debit": "0.00", "credit": "40.00"}]}
    assert (reversal["reverses_id"], reversal["reversed_by_id"], reversal["posted_by"], reversal["memo"]) == \
        (payment["id"], None, "admin@acme.com", f"Reversal of supplier payment {payment['number']}")
    assert [(l["account"], l["debit"], l["credit"]) for l in reversal["lines"]] == [("2000", "0.00", "40.00"),
                                                                                  ("1000", "40.00", "0.00")]


def test_journals_by_date_kind_and_page(client, w):
    acct, _, _ = history(client, w)
    kinds = lambda **p: [(e["posting_date"], e["ref_type"]) for e in journals(client, acct, **p)]
    assert kinds(**{"from": "2026-12-11", "to": "2026-12-12"}) == [("2026-12-12", "VENDOR_PAYMENT"),
                                                                    ("2026-12-11", "SUPPLIER_BILL")]
    assert kinds(**{"from": "2026-12-12"}) == [("2026-12-13", "VENDOR_PAYMENT"), ("2026-12-12", "VENDOR_PAYMENT")]
    assert kinds(to="2026-12-10") == [("2026-12-10", "PO_RECEIPT")]
    assert kinds(ref_type="SUPPLIER_BILL") == [("2026-12-11", "SUPPLIER_BILL")]
    assert kinds(limit=2, offset=1) == [("2026-12-12", "VENDOR_PAYMENT"), ("2026-12-11", "SUPPLIER_BILL")]
    r = client.get("/reports/journals", headers=acct, params={"from": "2026-12-12", "to": "2026-12-11"})
    assert (r.status_code, r.json()["error"]) == (422, "The start date is after the end date")
    for bad in ({"from": "12/11/2026"}, {"to": "2026-13-01"}, {"ref_type": "bill; drop"}, {"ref_type": "x" * 21},
                {"limit": 0}, {"limit": 201}, {"offset": -1}):
        assert client.get("/reports/journals", headers=acct, params=bad).status_code == 422, bad


def test_journals_are_for_finance_of_their_own_company(client, w):
    history(client, w)
    for role in ("purchaser", "approver", "warehouse", "sales"):
        assert client.get("/reports/journals", headers=user(client, w, f"{role}@acme.com", role)).status_code == 403, role
    assert len(journals(client, w["h"])) == 4
    assert journals(client, signup(client, "Other Co", "boss@other.com")) == []
