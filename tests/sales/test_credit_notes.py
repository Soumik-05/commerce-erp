"""Credit notes (roadmap 1.7): one per return, numbered CN-26-27-000001, the invoice line's amounts in proportion to
what came back (each of CGST, SGST, IGST on its own; the credit note that completes an invoice line takes the rest, so
its GST split matches the invoice), the parties as on the invoice. Posted Dr 4100 / Dr GST, crediting what the invoice
leaves open first (Cr 1100) and giving the rest back to the receipts that paid it, newest allocation first, as their
advances (Cr 2300). Never changed or reversed; refused after the GST time limit (section 34(2))."""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest
import sqlalchemy as sa

from tests.conftest import (ON_PG, assert_receipts_reconcile, assert_returns_match_postings, gstin, posting_counts,
                            signup, user)

KA = gstin("29")
REASON = "damaged in transit"


@pytest.fixture
def shop(client, books_at):
    """A Maharashtra company on 2026-12-16 with chips (5 %, HSN 20052000) and nuts (18 %), 50 of each at 10, a
    customer in its state and a registered one in Karnataka, and an accountant."""
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "CHIPS": mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5",
                                        "hsn_code": "20052000"}),
         "NUTS": mk("/items", {"sku": "NUTS", "name": "Cashew nuts", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"}),
         "mh": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27"}),
         "ka": mk("/partners", {"kind": "customer", "name": "Bengaluru Foods", "gstin": KA})}
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w[s], "qty": "50", "unit_price": "10"} for s in ("CHIPS", "NUTS")]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": w["wh"], "lines": [
        {"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]}).status_code == 200
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    return w


def invoiced(client, w, lines: dict, customer="mh", price="100"):
    """An order of these quantities ({sku: qty}) at price, shipped whole and invoiced: (order, shipment, invoice)."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"], "lines": [
        {"item_id": w[s], "qty": q, "unit_price": price} for s, q in lines.items()]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    s = client.post(f"/sales-orders/{so['id']}/shipments", headers=w["h"], json={
        "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in so["lines"]]}).json()
    inv = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/invoice", headers=w["h"])
    assert inv.status_code == 201, inv.text
    return so, s, inv.json()


def returned(client, w, so, s, qtys: dict, **extra) -> dict:
    line = {l["item_id"]: l["id"] for l in s["lines"]}
    r = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=w["h"], json={
        "lines": [{"line_id": line[w[k]], "qty": q} for k, q in qtys.items()], "reason": REASON, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def credit(client, w, so, ret, h=None, **body):
    return client.post(f"/sales-orders/{so['id']}/returns/{ret['id']}/credit-note", headers=h or w["h"], json=body or None)


def pay(client, w, customer, amount, invoice, day=None):
    r = client.post("/receipts", headers=w["h"], json={"customer_id": w[customer], "amount": amount, "method": "bank",
                    "allocations": [{"invoice_id": invoice["id"], "amount": amount}],
                    **({"receipt_date": day} if day else {})})
    assert r.status_code == 201, r.text
    return r.json()


def entry(client, w, number):
    [e] = [e for e in client.get("/reports/journals", headers=w["h"], params={"ref_type": "CREDIT_NOTE"}).json()
           if number in e["memo"]]
    return sorted((l["account"], l["debit"], l["credit"]) for l in e["lines"])


def balance(client, w, code) -> D:
    rows = {r["code"]: D(r["balance"]) for r in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]}
    assert sum(rows.values(), D("0")) == 0
    return rows.get(code, D("0"))


def checked():
    assert_receipts_reconcile()
    assert_returns_match_postings()


def test_a_credit_note_gives_back_an_open_invoice_in_proportion_and_three_add_up_to_it(client, shop):
    """3 chips at 33.33 invoiced: 99.99, CGST 2.50, SGST 2.50. One back: CN-26-27-000001 of 33.33, 0.83 and 0.83,
    Dr 4100 / Dr 2101 / Dr 2102 / Cr 1100 34.99; the invoice owes 70.00 and the order too. The other two, one at a time:
    the last takes the rest (0.84 each), so the three credit notes add up exactly to the invoice line, the invoice is
    credited, and the order with nothing left to pay is paid."""
    w = shop
    so, s, inv = invoiced(client, w, {"CHIPS": "3"}, price="33.33")
    assert (inv["total"], inv["cgst_total"], inv["sgst_total"]) == ("104.99", "2.50", "2.50")
    ret = returned(client, w, so, s, {"CHIPS": "1"})
    ar = balance(client, w, "1100")
    r = credit(client, w, so, ret)
    assert r.status_code == 201, r.text
    note = r.json()
    me = client.get("/me", headers=w["h"]).json()["id"]
    assert (note["number"], note["so_id"], note["so_number"], note["invoice_id"], note["invoice_number"],
            note["invoice_date"], note["return_id"], note["note_date"], note["reason"], note["created_by"]) == \
           ("CN-26-27-000001", so["id"], so["number"], inv["id"], inv["number"], "2026-12-16", ret["id"], "2026-12-16",
            REASON, me)
    assert (note["net_total"], note["cgst_total"], note["sgst_total"], note["igst_total"], note["tax_total"], note["total"]) == \
           ("33.33", "0.83", "0.83", "0.00", "1.66", "34.99")
    assert note["seller"] == inv["seller"] and note["buyer"] == inv["buyer"] and note["supply"] == "intra"
    assert [(l["description"], l["hsn_code"], l["gst_rate"], l["qty"], l["unit_price"], l["taxable_value"], l["cgst"],
             l["sgst"], l["igst"], l["tax"], l["total"]) for l in note["lines"]] == \
           [("Potato chips", "20052000", "5.00", "1.0000", "33.33", "33.33", "0.83", "0.83", "0.00", "1.66", "34.99")]
    assert entry(client, w, note["number"]) == [("1100", "0.00", "34.99"), ("2101", "0.83", "0.00"),
                                                ("2102", "0.83", "0.00"), ("4100", "33.33", "0.00")]
    assert balance(client, w, "1100") == ar - D("34.99")
    assert {k: note["order"][k] for k in ("status", "credited", "due", "payable", "paid")} == \
           {"status": "invoiced", "credited": "34.99", "due": "70.00", "payable": "70.00", "paid": "0.00"}
    got = client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()
    assert (got["credited"], got["balance"], got["payment_status"]) == ("34.99", "70.00", "unpaid")
    assert got["credit_notes"] == [{"id": note["id"], "number": note["number"], "note_date": "2026-12-16", "total": "34.99"}]
    [back] = client.get(f"/sales-orders/{so['id']}/returns", headers=w["h"]).json()
    assert (back["credit_note_id"], back["credit_note_number"]) == (note["id"], note["number"])
    checked()
    notes = [note]
    for _ in range(2):
        r = credit(client, w, so, returned(client, w, so, s, {"CHIPS": "1"}))
        assert r.status_code == 201, r.text
        notes.append(r.json())
    assert [(n["net_total"], n["cgst_total"], n["sgst_total"]) for n in notes] == \
           [("33.33", "0.83", "0.83"), ("33.33", "0.83", "0.83"), ("33.33", "0.84", "0.84")]
    assert sum(D(n["total"]) for n in notes) == D(inv["total"])
    got = client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()
    assert (got["credited"], got["balance"], got["payment_status"]) == ("104.99", "0.00", "credited")
    order = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert (order["status"], order["due"], order["payable"]) == ("paid", "0.00", "0.00")
    assert [i["number"] for i in client.get("/invoices", headers=w["h"], params={"payment_status": "credited"}).json()] == \
           [inv["number"]]
    assert client.get("/invoices", headers=w["h"], params={"payment_status": "open"}).json() == []
    assert balance(client, w, "1100") == ar - D(inv["total"])
    assert client.get("/reports/receivables", headers=w["h"]).json()["lines"] == []
    checked()


def test_an_inter_state_credit_note_gives_back_igst_and_the_gst_summary_reports_it_apart(client, shop):
    """2 nuts at 100 to Karnataka: IGST 36.00. One back: 100.00 and IGST 18.00, Dr 2103. The GST summary of the month
    lists the invoice under output, the credit note apart (inter, B2B), output_net and net after it, and still matches
    the accounts."""
    w = shop
    so, s, inv = invoiced(client, w, {"NUTS": "2"}, customer="ka")
    note = credit(client, w, so, returned(client, w, so, s, {"NUTS": "1"})).json()
    assert (note["net_total"], note["cgst_total"], note["igst_total"], note["total"], note["supply"], note["b2b"]) == \
           ("100.00", "0.00", "18.00", "118.00", "inter", True)
    assert entry(client, w, note["number"]) == [("1100", "0.00", "118.00"), ("2103", "18.00", "0.00"),
                                                ("4100", "100.00", "0.00")]
    gst = client.get("/reports/gst", headers=w["h"], params={"from": "2026-12-01", "to": "2026-12-31"}).json()
    assert gst["output"]["totals"] == {"taxable": "200.00", "cgst": "0.00", "sgst": "0.00", "igst": "36.00"}
    assert gst["credit_notes"]["rows"] == [{"rate": "18.00", "supply": "inter", "kind": "B2B", "taxable": "100.00",
                                            "cgst": "0.00", "sgst": "0.00", "igst": "18.00"}]
    assert gst["output_net"] == {"taxable": "100.00", "cgst": "0.00", "sgst": "0.00", "igst": "18.00"}
    assert gst["net"]["igst"] == "18.00" and gst["matches"] is True
    checked()


def test_a_paid_invoices_credit_note_gives_the_money_back_to_its_receipt_as_an_advance(client, shop):
    """One nut, 118.00, paid in full. It comes back: nothing is open, so the credit note takes the allocation off and
    the receipt keeps 118.00 as the customer's advance (Cr 2300); the invoice is credited, paid 0, and the order paid."""
    w = shop
    so, s, inv = invoiced(client, w, {"NUTS": "1"})
    rc = pay(client, w, "mh", "118", inv)
    note = credit(client, w, so, returned(client, w, so, s, {"NUTS": "1"})).json()
    assert entry(client, w, note["number"]) == [("2101", "9.00", "0.00"), ("2102", "9.00", "0.00"),
                                                ("2300", "0.00", "118.00"), ("4100", "100.00", "0.00")]
    got = client.get(f"/receipts/{rc['id']}", headers=w["h"]).json()
    assert (got["unallocated"], got["allocated"]) == ("118.00", "0.00")
    assert [(a["kind"], a["amount"], a["standing"]) for a in got["allocations"]] == \
           [("allocation", "118.00", False), ("credit_note", "-118.00", False)]
    i = client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()
    assert (i["paid"], i["credited"], i["balance"], i["payment_status"]) == ("0.00", "118.00", "0.00", "credited")
    order = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert (order["status"], order["paid"], order["credited"], order["due"]) == ("paid", "0.00", "118.00", "0.00")
    assert client.get("/reports/customer-advances", headers=w["h"]).json()["total"] == "118.00"
    assert balance(client, w, "2300") == D("-118.00")
    checked()


def test_a_partly_paid_invoice_is_credited_from_what_is_open_first_then_the_newest_allocation(client, shop):
    """Two nuts, 236.00, paid 100 then 50 by two receipts. One comes back (118.00): 86.00 was open (Cr 1100), the other
    32.00 comes off the newest allocation, the 50 of the second receipt, taken off whole and 18.00 applied again; the
    first receipt is untouched. The invoice is then settled: 118 paid, 118 credited."""
    w = shop
    so, s, inv = invoiced(client, w, {"NUTS": "2"})
    first, second = pay(client, w, "mh", "100", inv), pay(client, w, "mh", "50", inv)
    note = credit(client, w, so, returned(client, w, so, s, {"NUTS": "1"})).json()
    assert entry(client, w, note["number"]) == [("1100", "0.00", "86.00"), ("2101", "9.00", "0.00"),
                                                ("2102", "9.00", "0.00"), ("2300", "0.00", "32.00"),
                                                ("4100", "100.00", "0.00")]
    one, two = (client.get(f"/receipts/{r['id']}", headers=w["h"]).json() for r in (first, second))
    assert (one["unallocated"], [a["kind"] for a in one["allocations"]]) == ("0.00", ["allocation"])
    assert (two["unallocated"], two["allocated"]) == ("32.00", "18.00")
    assert [(a["kind"], a["amount"], a["standing"]) for a in two["allocations"]] == \
           [("allocation", "50.00", False), ("credit_note", "-50.00", False), ("allocation", "18.00", True)]
    i = client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()
    assert (i["paid"], i["credited"], i["balance"], i["payment_status"]) == ("118.00", "118.00", "0.00", "paid")
    order = client.get(f"/sales-orders/{so['id']}", headers=w["h"]).json()
    assert (order["status"], order["paid"], order["credited"], order["due"]) == ("paid", "118.00", "118.00", "0.00")
    checked()


def test_one_credit_note_per_posted_return_and_a_credited_return_stands(client, shop):
    w = shop
    so, s, _ = invoiced(client, w, {"CHIPS": "3"})
    ret = returned(client, w, so, s, {"CHIPS": "1"})
    note = credit(client, w, so, ret).json()
    before = posting_counts()
    r = credit(client, w, so, ret)
    assert r.status_code == 409 and r.json() == {"error": "This return already has a credit note",
                                                 "detail": {"credit_note_id": note["id"], "number": note["number"]}}
    r = client.post(f"/sales-orders/{so['id']}/returns/{ret['id']}/reverse", headers=w["acct"], json={"reason": "wrong"})
    assert r.status_code == 409 and r.json()["error"] == "This return has a credit note: it stands"
    other = returned(client, w, so, s, {"CHIPS": "1"})
    assert client.post(f"/sales-orders/{so['id']}/returns/{other['id']}/reverse", headers=w["acct"],
                       json={"reason": "keyed twice"}).status_code == 200
    r = credit(client, w, so, other)
    assert r.status_code == 409 and r.json()["error"] == "This return is reversed"
    assert posting_counts()[0] == before[0] + 2              # only the second return and its reversal posted
    for m in ("PATCH", "PUT", "DELETE"):
        assert client.request(m, f"/credit-notes/{note['id']}", headers=w["h"], json={"total": "0"}).status_code == 405
    checked()


def test_a_credit_note_is_dated_on_or_after_the_return_and_never_after_the_gst_time_limit(client, shop, books_at):
    """Before its return: 409; in the future: 422. An invoice of 2026-12-16 (financial year 2026-27) takes credit notes
    up to 30 November 2027; on 1 December 2027 the goods may still come back, but its credit note is refused."""
    w = shop
    so, s, inv = invoiced(client, w, {"CHIPS": "3"})
    ret = returned(client, w, so, s, {"CHIPS": "1"})
    assert credit(client, w, so, ret, posting_date="2026-12-15").status_code == 409
    assert credit(client, w, so, ret, posting_date="2026-12-17").status_code == 422
    books_at("2027-11-30T06:00:00+00:00")
    assert credit(client, w, so, ret).status_code == 201                                  # the last day: allowed
    books_at("2027-12-01T06:00:00+00:00")
    late = returned(client, w, so, s, {"CHIPS": "1"})
    r = credit(client, w, so, late)
    assert r.status_code == 409 and r.json() == {"error": "Too late for a GST credit note on this invoice", "detail": {
        "invoice_id": inv["id"], "number": inv["number"], "last_day": "2027-11-30"}}
    checked()


def test_a_return_and_its_credit_note_are_never_dated_before_a_receipt_paying_its_invoice(client, shop, books_at):
    """A receipt paying the invoice is one of the order's postings (1.6), so the return, and its credit note that takes
    the allocation back, come on or after it."""
    w = shop
    so, s, inv = invoiced(client, w, {"NUTS": "1"})
    books_at("2026-12-20T06:00:00+00:00")
    pay(client, w, "mh", "118", inv, day="2026-12-20")
    line = s["lines"][0]["id"]
    r = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=w["h"], json={
        "lines": [{"line_id": line, "qty": "1"}], "reason": REASON, "posting_date": "2026-12-19"})
    assert r.status_code == 409 and r.json()["detail"] == {"last_posting_date": "2026-12-20"}
    ret = returned(client, w, so, s, {"NUTS": "1"}, posting_date="2026-12-20")
    assert credit(client, w, so, ret, posting_date="2026-12-19").status_code == 409
    assert credit(client, w, so, ret, posting_date="2026-12-20").status_code == 201
    checked()


def test_a_credit_note_is_idempotent_and_of_its_own_company_and_sales(client, shop):
    w = shop
    so, s, _ = invoiced(client, w, {"CHIPS": "3"})
    ret = returned(client, w, so, s, {"CHIPS": "1"})
    assert credit(client, w, so, ret, h=w["acct"]).status_code == 403           # no sales.write
    other = signup(client, "Other Co", "boss@other.com")
    assert credit(client, w, so, ret, h=other).status_code == 404
    key = {**w["h"], "Idempotency-Key": "cn-1"}
    first, again = credit(client, w, so, ret, h=key), credit(client, w, so, ret, h=key)
    assert first.status_code == again.status_code == 201 and first.json()["id"] == again.json()["id"]
    note = first.json()
    for path in (f"/credit-notes/{note['id']}", f"/sales-orders/{so['id']}/credit-notes"):
        assert client.get(path, headers=other).status_code == 404
    assert client.get("/credit-notes", headers=other).json() == []
    assert [n["number"] for n in client.get("/credit-notes", headers=w["acct"]).json()] == [note["number"]]   # sales.read
    assert [n["number"] for n in client.get(f"/sales-orders/{so['id']}/credit-notes", headers=w["h"]).json()] == [note["number"]]
    assert client.get("/credit-notes", headers=w["h"], params={"customer_id": w["ka"]}).json() == []
    assert client.get("/credit-notes", headers=w["h"], params={"from": "2026-12-17", "to": "2026-12-31"}).json() == []


def test_credit_note_lines_take_the_invoice_line_in_proportion_and_the_last_the_rest():
    """The rule on its own, flat (before 1.4: one rate on the order, tax unsplit) and per line, with the paisa
    remainders: an invoice line of 3 at 3.33 (9.99, tax 1.80 flat; CGST 0.25 and SGST 0.25 per line) back one at a
    time."""
    from app.modules.sales.credit_notes import _lines
    for flat, il in ((True, NS(id=1, shipment_line_id=7, item_id=1, description="d", uom="nos", hsn_code=None,
                               gst_rate=None, qty=D("3"), unit_price=D("3.33"), taxable_value=D("9.99"), cgst=None,
                               sgst=None, igst=None, tax=D("1.80"))),
                     (False, NS(id=1, shipment_line_id=7, item_id=1, description="d", uom="nos", hsn_code="1234",
                                gst_rate=D("5"), qty=D("3"), unit_price=D("3.33"), taxable_value=D("9.99"), cgst=D("0.25"),
                                sgst=D("0.25"), igst=D("0.00"), tax=D("0.50")))):
        prev, got = {}, []
        for n in range(3):
            [ln] = _lines(NS(tenant_id=1, lines=[NS(id=n, shipment_line_id=7, qty=D("1"))]), {7: il}, prev, flat)
            got.append((ln.taxable_value, ln.tax, ln.cgst))
            p = prev.setdefault(1, {"qty": D("0"), "taxable": D("0"), "cgst": D("0"), "sgst": D("0"), "igst": D("0"),
                                    "tax": D("0")})
            for k, v in (("qty", ln.qty), ("taxable", ln.taxable_value), ("cgst", ln.cgst or 0), ("sgst", ln.sgst or 0),
                         ("igst", ln.igst or 0), ("tax", ln.tax)):
                p[k] += v
        assert sum(t for t, _, _ in got) == D("9.99") and sum(x for _, x, _ in got) == il.tax
        assert got == ([(D("3.33"), D("0.60"), None)] * 3 if flat else
                       [(D("3.33"), D("0.16"), D("0.08")), (D("3.33"), D("0.16"), D("0.08")),
                        (D("3.33"), D("0.18"), D("0.09"))])


def test_the_database_refuses_a_changed_credit_note_or_one_over_its_invoice_line(client, shop):
    if not ON_PG:
        pytest.skip("triggers are PostgreSQL's")
    w = shop
    so, s, _ = invoiced(client, w, {"CHIPS": "2"})
    note = credit(client, w, so, returned(client, w, so, s, {"CHIPS": "2"})).json()
    from app.core.db import engine
    for sql in ("UPDATE credit_notes SET total = 0 WHERE id = :n", "DELETE FROM credit_note_lines WHERE credit_note_id = :n",
                "UPDATE invoice_balances SET credited = credited + 1000",
                "INSERT INTO credit_note_lines (tenant_id, credit_note_id, invoice_line_id, return_line_id, item_id, "
                "description, uom, hsn_code, gst_rate, qty, unit_price, taxable_value, cgst, sgst, igst, tax) "
                "SELECT tenant_id, credit_note_id, invoice_line_id, return_line_id + 1000, item_id, description, uom, "
                "hsn_code, gst_rate, qty, unit_price, taxable_value, cgst, sgst, igst, tax FROM credit_note_lines "
                "WHERE credit_note_id = :n"):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text(sql), {"n": note["id"]})
            c.commit()


@pytest.mark.skipif(not (os.getenv("TEST_DATABASE_URL") or "").startswith("postgresql"), reason="needs PostgreSQL")
def test_credit_notes_of_one_paid_invoice_at_once_each_take_back_their_own(client, shop):
    """Two returns of one paid invoice credited at once: they lock the customer, then the order, so each sees what the
    other gave back; the receipt ends with both as its advance and the books agree."""
    w = shop
    so, s, inv = invoiced(client, w, {"NUTS": "2"})
    rc = pay(client, w, "mh", "236", inv)
    rets = [returned(client, w, so, s, {"NUTS": "1"}) for _ in range(2)]
    with ThreadPoolExecutor(2) as ex:
        answers = [f.result() for f in [ex.submit(credit, client, w, so, r) for r in rets]]
    assert sorted(r.status_code for r in answers) == [201, 201], [r.text for r in answers]
    assert client.get(f"/receipts/{rc['id']}", headers=w["h"]).json()["unallocated"] == "236.00"
    assert client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()["payment_status"] == "credited"
    checked()


@pytest.mark.parametrize("paid, given_back", [("210.00", "105.00"), ("150.00", "45.00")])
def test_a_receipt_reversed_after_a_credit_note_gave_part_back_takes_out_of_2300_only_its_advance(client, shop, paid,
                                                                                                    given_back):
    """R30: 2 chips at 100 + 5 % invoiced (210.00), paid 210.00 (or 150.00), one returned and credited (105.00, all of
    it, or 45.00 of it, given back to the receipt's advance), then the receipt bounces. Its reversal undoes its own
    entries and moves what the credit note gave back from 2300 to 1100 again (one more RECEIPT entry): the invoice
    owes 105.00, which is the whole of 1100, and 2300 holds nothing."""
    w = shop
    so, s, inv = invoiced(client, w, {"CHIPS": "2"})
    rc = pay(client, w, "mh", paid, inv)
    assert credit(client, w, so, returned(client, w, so, s, {"CHIPS": "1"})).status_code == 201
    assert client.get(f"/receipts/{rc['id']}", headers=w["h"]).json()["unallocated"] == given_back
    r = client.post(f"/receipts/{rc['id']}/reverse", headers=w["acct"], json={"reason": "bounced"})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["unallocated"]) == ("reversed", "0.00")
    assert client.get(f"/invoices/{inv['id']}", headers=w["h"]).json()["balance"] == "105.00"
    assert (balance(client, w, "1100"), balance(client, w, "2300")) == (D("105.00"), D("0.00"))
    [moved] = [e for e in client.get("/reports/journals", headers=w["h"], params={"ref_type": "RECEIPT"}).json()
               if "what credit notes gave back" in e["memo"]]
    assert sorted((l["account"], l["debit"], l["credit"]) for l in moved["lines"]) == [
        ("1100", "0.00", given_back), ("2300", given_back, "0.00")]
    checked()
