"""Reversal documents (roadmap 0.2.6). A posted shipment, receipt, production completion or payment is undone by new
rows that are its exact opposite, linked to it, never by changing it: stock, its value and the books end where they
were before the posting. Only an admin or an accountant reverses (posting.reverse), never their own posting unless
an admin, with a reason, dated like a posting."""
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, bill_received, make_widgets, posting_counts, signup, stock_up, user

REASON = {"reason": "posted by mistake"}


def state(client, w) -> dict:
    """Stock (qty, value) per item and warehouse and every account's balance, after checking that the stock ledger
    reconciles and that GL inventory (1200) equals the stock value."""
    from app.core.db import SessionLocal
    from app.modules.inventory.models import StockBalance
    items = {w["steel"], w["bolt"], w["widget"]}
    with SessionLocal() as db:
        stock = {(b.item_id, b.warehouse_id): (b.qty, b.value) for b in db.scalars(sa.select(StockBalance))
                 if b.item_id in items and (b.qty or b.value)}
    books = balances(client, w["h"])
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    assert books["1200"] == sum((v for _, v in stock.values()), Decimal("0"))
    return {"stock": stock, "books": books}


def balances(client, h, **params) -> dict:
    """Every account's balance (debit minus credit), from the trial balance."""
    tb = client.get("/reports/trial-balance", headers=h, params=params).json()
    return {r["code"]: Decimal(r["balance"]) for r in tb["accounts"]}


def rows(ref_type, ref_id) -> tuple[list, list]:
    """Every stock movement and journal entry (with its lines) of a document, as plain tuples, oldest first."""
    from app.core.db import engine
    with engine.connect() as c:
        stock = c.execute(sa.text("SELECT id, item_id, warehouse_id, qty_delta, value_delta, user_id, entry_date, "
                                  "reverses_id FROM stock_ledger WHERE ref_type = :t AND ref_id = :i ORDER BY id"),
                          {"t": ref_type, "i": ref_id}).all()
        entries = c.execute(sa.text("SELECT e.id, e.user_id, e.entry_date, e.reverses_id, a.code, l.debit, l.credit "
                                    "FROM journal_entries e JOIN journal_lines l ON l.entry_id = e.id "
                                    "JOIN accounts a ON a.id = l.account_id WHERE e.ref_type = :t AND e.ref_id = :i "
                                    "ORDER BY e.id, a.code"), {"t": ref_type, "i": ref_id}).all()
    return stock, entries


def me(client, h) -> int:
    return client.get("/me", headers=h).json()["id"]


def become(email, role):
    """Changes a user's role straight in the database (no endpoint does it yet; roadmap 0.2.8)."""
    from app.core.db import engine
    with engine.begin() as c:
        c.execute(sa.text("UPDATE users SET role = :r WHERE email = :e"), {"r": role, "e": email})


def refused(r, status, error):
    assert (r.status_code, r.json().get("error", r.json().get("detail"))) == (status, error), r.text
    return r.json().get("detail")


def audited(client, h, action):
    return [a for a in client.get("/reports/audit", headers=h, params={"limit": 500}).json() if a["action"] == action]


@pytest.fixture
def shop(client, world):
    """A company with stock bought and billed (steel, bolts: PO po), 10 widgets made from it, and an accountant, who
    may reverse."""
    po = stock_up(client, world)["id"]
    bill_received(client, world, po)
    assert make_widgets(client, world)[1].status_code == 200
    return {**world, "po": po, "acct": user(client, world, "acct@acme.com", "accountant")}


def sold(client, w, qty="4", h=None):
    """A confirmed sales order of qty widgets."""
    h = h or w["h"]
    so = client.post("/sales-orders", headers=h, json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["widget"], "qty": qty, "unit_price": "500"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=h).status_code == 200
    return so["id"]


def cancelled(client, w, so: int):
    """Cancels a confirmed order (roadmap 1.2), which releases the stock it holds (1.1)."""
    return client.post(f"/sales-orders/{so}/cancel", headers=w["h"], json={"reason": "customer withdrew the order"})


def shipped(client, w, h=None):
    so = sold(client, w, h=h)
    assert client.post(f"/sales-orders/{so}/ship", headers=h or w["h"]).status_code == 200
    return so


# ---- shipments
def test_reversing_a_shipment_puts_stock_and_books_back_exactly(client, shop):
    w = shop
    so = sold(client, w)
    before = state(client, w)
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    after_ship = state(client, w)
    assert after_ship != before
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    assert state(client, w) == before
    # the order can ship again (at the same cost: the average was restored), and that shipment be reversed again
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    assert state(client, w) == after_ship
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON).status_code == 200
    assert state(client, w) == before


def test_a_reversal_adds_exact_opposites_and_changes_nothing_posted(client, shop):
    w = shop
    so = shipped(client, w)
    stock, entries = rows("SO_SHIP", so)
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON).status_code == 200
    stock_now, entries_now = rows("SO_SHIP", so)
    assert stock_now[:len(stock)] == stock and entries_now[:len(entries)] == entries    # the posting is untouched
    acct = me(client, w["acct"])
    reversal = stock_now[len(stock):]
    assert [(r.item_id, r.warehouse_id, -r.qty_delta, -r.value_delta, r.reverses_id) for r in reversal] == \
           [(o.item_id, o.warehouse_id, o.qty_delta, o.value_delta, o.id) for o in stock]
    assert {r.user_id for r in reversal} == {acct}
    lines = entries_now[len(entries):]
    assert [(l.code, l.debit, l.credit) for l in lines] == [(o.code, o.credit, o.debit) for o in entries]
    assert {(l.reverses_id, l.user_id) for l in lines} == {(entries[0].id, acct)}
    [a] = audited(client, w["h"], "reverse_shipment")
    assert (a["entity"], a["entity_id"], a["user_id"]) == ("sales_order", so, acct)
    cogs = sum(Decimal(o.debit) for o in entries if o.code == "5000")
    [shipment] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()   # the shipment reversed (1.3)
    assert {**a["detail"], "value": Decimal(a["detail"]["value"])} == {
        "reason": "posted by mistake", "value": cogs, "posting_date": str(reversal[0].entry_date),
        "shipment_id": shipment["id"], "number": shipment["number"]}


def test_a_shipment_is_reversed_once_and_only_before_it_is_invoiced(client, shop):
    w = shop
    so = sold(client, w)
    reverse = lambda: client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON)
    refused(reverse(), 409, "Order is confirmed, expected shipped")               # nothing shipped yet
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    assert reverse().status_code == 200
    counts = posting_counts()
    refused(reverse(), 409, "Order is confirmed, expected shipped")               # never twice
    assert posting_counts() == counts
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{so}/invoice", headers=w["h"]).status_code == 200
    counts = posting_counts()
    refused(reverse(), 409, "Order is invoiced, expected shipped")                # an invoice needs a credit note (1.7)
    assert posting_counts() == counts


@pytest.mark.parametrize("role", ["purchaser", "approver", "warehouse", "sales"])
def test_only_an_admin_or_an_accountant_reverses_postings(client, shop, role):
    w = shop
    so = shipped(client, w)
    h = user(client, w, f"{role}@acme.com", role)
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=h, json=REASON)
    assert r.status_code == 403, r.text
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON).status_code == 200


def test_nobody_reverses_their_own_posting_except_an_admin(client, shop):
    w = shop
    seller = user(client, w, "sam@acme.com", "sales")
    so = shipped(client, w, h=seller)
    become("sam@acme.com", "accountant")                    # Sam shipped it, and may now reverse postings
    counts = posting_counts()
    refused(client.post(f"/sales-orders/{so}/shipment/reverse", headers=seller, json=REASON), 403,
            "You cannot reverse your own posting")
    assert posting_counts() == counts
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=REASON).status_code == 200
    own = shipped(client, w)                                # the admin's own shipment: an admin may
    assert client.post(f"/sales-orders/{own}/shipment/reverse", headers=w["h"], json=REASON).status_code == 200


def test_a_reversal_is_dated_like_a_posting(client, world, books_at):
    w = world
    books_at("2026-11-20T06:30:00+00:00")                   # 20 November in India
    stock_up(client, w)
    assert make_widgets(client, w)[1].status_code == 200
    so = shipped(client, w)
    cogs = state(client, w)["books"]["5000"]
    books_at("2026-12-13T06:30:00+00:00")
    assert client.post("/periods/2026-11/close", headers=w["h"]).status_code == 200
    acct = user(client, w, "acct@acme.com", "accountant")
    reverse = lambda day=None: client.post(f"/sales-orders/{so}/shipment/reverse", headers=acct,
                                           json={**REASON, **({"posting_date": day} if day else {})})
    assert refused(reverse("2026-11-25"), 409, "This date is in a closed period") == {"closed_through": "2026-11-30"}
    assert refused(reverse("2026-12-14"), 422, "Posting date cannot be in the future") == {"today": "2026-12-13"}
    assert reverse().status_code == 200                     # reversed in December, the November posting untouched
    stock, _ = rows("SO_SHIP", so)
    assert [(str(r.entry_date), r.reverses_id is None) for r in stock] == [("2026-11-20", True), ("2026-12-13", False)]
    nov = balances(client, w["h"], as_of="2026-11-30")
    assert nov["5000"] == cogs > 0 and state(client, w)["books"]["5000"] == 0
    # a reversal is never dated before the posting it reverses
    books_at("2026-12-14T06:30:00+00:00")
    later = shipped(client, w)
    refused(client.post(f"/sales-orders/{later}/shipment/reverse", headers=acct,
                        json={**REASON, "posting_date": "2026-12-13"}), 409, "This document already has a later posting")


def test_a_reversal_needs_a_reason(client, shop):
    w = shop
    so = shipped(client, w)
    for body in (None, {}, {"reason": ""}, {"reason": "x" * 501}):
        assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["acct"], json=body).status_code == 422


def test_a_reversal_is_idempotent(client, shop):
    w = shop
    so = shipped(client, w)
    h = {**w["acct"], "Idempotency-Key": "reverse-1"}
    first = client.post(f"/sales-orders/{so}/shipment/reverse", headers=h, json=REASON)
    counts = posting_counts()
    again = client.post(f"/sales-orders/{so}/shipment/reverse", headers=h, json=REASON)
    assert (first.status_code, again.status_code, again.json()) == (200, 200, first.json())
    assert posting_counts() == counts
    refused(client.post(f"/sales-orders/{so}/shipment/reverse", headers=h, json={"reason": "another reason"}), 422,
            "Idempotency-Key was already used for a different request")


def test_another_companys_documents_cannot_be_reversed(client, shop):
    w = shop
    so = shipped(client, w)
    other = signup(client, "Other Co", "boss@other.com")
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=other, json=REASON).status_code == 404
    assert rows("SO_SHIP", so)[0][-1].reverses_id is None


# ---- payments
def invoiced(client, w) -> tuple[int, Decimal]:
    """A shipped and invoiced sales order, and what it owes (net plus GST)."""
    so = shipped(client, w)
    r = client.post(f"/sales-orders/{so}/invoice", headers=w["h"])
    assert r.status_code == 200, r.text
    return so, Decimal(r.json()["net_total"]) + Decimal(r.json()["tax_total"])


def pay(client, h, path, amount):
    r = client.post(path, headers=h, json={"amount": str(amount)})
    assert r.status_code == 200, r.text
    return r.json()


def test_reversing_customer_payments_puts_cash_and_receivables_back(client, shop):
    w = shop
    so, due = invoiced(client, w)
    before = state(client, w)
    pay(client, w["h"], f"/sales-orders/{so}/payments", "100")
    assert pay(client, w["h"], f"/sales-orders/{so}/payments", due - 100)["status"] == "paid"
    listed = client.get(f"/sales-orders/{so}/payments", headers=w["h"]).json()
    assert [(Decimal(p["amount"]), p["reversed"]) for p in listed] == [(100, False), (due - 100, False)]
    first, last = (p["id"] for p in listed)
    r = client.post(f"/sales-orders/{so}/payments/{last}/reverse", headers=w["acct"], json=REASON)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], Decimal(r.json()["paid"])) == ("invoiced", 100)   # owed again
    assert client.post(f"/sales-orders/{so}/payments/{first}/reverse", headers=w["acct"], json=REASON).status_code == 200
    assert state(client, w) == before
    assert [p["reversed"] for p in client.get(f"/sales-orders/{so}/payments", headers=w["h"]).json()] == [True, True]
    [a, _] = audited(client, w["h"], "reverse_payment")
    assert (a["entity"], a["entity_id"], a["detail"]["payment_id"], Decimal(a["detail"]["amount"])) == \
           ("sales_order", so, first, 100)
    assert pay(client, w["h"], f"/sales-orders/{so}/payments", due)["status"] == "paid"   # and can be paid again


def test_reversing_a_supplier_payment_puts_cash_and_payables_back(client, shop):
    w = shop
    before = state(client, w)
    assert Decimal(pay(client, w["h"], f"/purchase-orders/{w['po']}/payments", "150")["paid"]) == 150
    [p] = client.get(f"/purchase-orders/{w['po']}/payments", headers=w["h"]).json()
    assert (Decimal(p["amount"]), p["reversed"]) == (150, False)
    r = client.post(f"/purchase-orders/{w['po']}/payments/{p['id']}/reverse", headers=w["acct"], json=REASON)
    assert r.status_code == 200, r.text
    assert Decimal(r.json()["paid"]) == 0
    assert state(client, w) == before
    [a] = audited(client, w["h"], "reverse_payment")
    assert (a["entity"], a["entity_id"], Decimal(a["detail"]["amount"])) == ("purchase_order", w["po"], 150)


def test_a_payment_is_reversed_once_and_only_from_its_own_order(client, shop):
    w = shop
    so, due = invoiced(client, w)
    other, _ = invoiced(client, w)
    pay(client, w["h"], f"/sales-orders/{so}/payments", "10")
    pay(client, w["h"], f"/sales-orders/{other}/payments", "10")
    [p] = client.get(f"/sales-orders/{so}/payments", headers=w["h"]).json()
    [q] = client.get(f"/sales-orders/{other}/payments", headers=w["h"]).json()
    reverse = lambda payment, order=so: client.post(f"/sales-orders/{order}/payments/{payment}/reverse",
                                                    headers=w["acct"], json=REASON)
    shipment = rows("SO_SHIP", so)[1][0].id
    counts = posting_counts()
    for payment in (q["id"], shipment, 10 ** 9):      # another order's payment, another kind of posting, none
        refused(reverse(payment), 404, "Payment not found")
    refused(client.post(f"/purchase-orders/{w['po']}/payments/{p['id']}/reverse", headers=w["acct"], json=REASON),
            404, "Payment not found")                 # a customer payment is no supplier payment
    assert posting_counts() == counts
    assert reverse(p["id"]).status_code == 200
    counts = posting_counts()
    refused(reverse(p["id"]), 409, "Already reversed")
    reversal = max(e.id for e in rows("RECEIPT", p["receipt_id"])[1])     # a payment is a receipt (roadmap 1.6)
    refused(reverse(reversal), 404, "Payment not found")   # a reversal is not reversed: pay again instead
    assert posting_counts() == counts
    outsider = signup(client, "Other Co", "boss@other.com")
    assert client.post(f"/sales-orders/{other}/payments/{q['id']}/reverse", headers=outsider, json=REASON).status_code == 404
    assert client.get(f"/sales-orders/{other}/payments", headers=outsider).status_code == 404


def test_an_accountant_cannot_reverse_their_own_payment(client, shop):
    w = shop
    so, _ = invoiced(client, w)
    pay(client, w["acct"], f"/sales-orders/{so}/payments", "10")          # accountants post payments too
    [p] = client.get(f"/sales-orders/{so}/payments", headers=w["h"]).json()
    counts = posting_counts()
    refused(client.post(f"/sales-orders/{so}/payments/{p['id']}/reverse", headers=w["acct"], json=REASON), 403,
            "You cannot reverse your own posting")
    assert posting_counts() == counts
    colleague = user(client, w, "ada@acme.com", "accountant")
    assert client.post(f"/sales-orders/{so}/payments/{p['id']}/reverse", headers=colleague, json=REASON).status_code == 200
    pay(client, w["h"], f"/purchase-orders/{w['po']}/payments", "10")    # an admin may reverse their own
    [p] = client.get(f"/purchase-orders/{w['po']}/payments", headers=w["h"]).json()
    assert client.post(f"/purchase-orders/{w['po']}/payments/{p['id']}/reverse", headers=w["h"], json=REASON).status_code == 200


def test_a_payment_posted_before_reversals_only_an_admin_reverses(client, shop):
    """Journal entries made before 0.2.6 do not record who posted them, so nobody can show it was someone else."""
    from app.core.db import engine
    w = shop
    so, _ = invoiced(client, w)
    with engine.begin() as c:                              # a payment as the old code posted it: no user
        t, day = c.execute(sa.text("SELECT tenant_id, entry_date FROM journal_entries WHERE ref_type = 'INVOICE'")).one()
        entry = c.execute(sa.text("INSERT INTO journal_entries (tenant_id, ref_type, ref_id, memo, entry_date, created_at) "
                                  "VALUES (:t, 'PAYMENT', :so, 'Payment', :d, CURRENT_TIMESTAMP) RETURNING id"),
                          {"t": t, "so": so, "d": day}).scalar()
        for code, debit, credit in (("1000", 10, 0), ("1100", 0, 10)):
            c.execute(sa.text("INSERT INTO journal_lines (tenant_id, entry_id, account_id, debit, credit) SELECT :t, :e, id, "
                              ":dr, :cr FROM accounts WHERE tenant_id = :t AND code = :code"),
                      {"t": t, "e": entry, "dr": debit, "cr": credit, "code": code})
        c.execute(sa.text("UPDATE sales_orders SET paid = paid + 10 WHERE id = :so"), {"so": so})
        # and the receipt the 1.6 migration made of it: no user either, applied to the order's invoice
        receipt = c.execute(sa.text(
            "INSERT INTO customer_receipts (tenant_id, number, customer_id, receipt_date, amount, unallocated, method, "
            "status, entry_id, created_at) SELECT :t, 'RC-26-27-000099', customer_id, :d, 10, 0, 'other', 'posted', :e, "
            "CURRENT_TIMESTAMP FROM sales_orders WHERE id = :so RETURNING id"), {"t": t, "d": day, "e": entry, "so": so}).scalar()
        invoice = c.execute(sa.text("SELECT id FROM invoices WHERE so_id = :so"), {"so": so}).scalar()
        c.execute(sa.text("INSERT INTO receipt_allocations (tenant_id, receipt_id, invoice_id, kind, amount, allocation_date, "
                          "created_at) VALUES (:t, :r, :i, 'allocation', 10, :d, CURRENT_TIMESTAMP)"),
                  {"t": t, "r": receipt, "i": invoice, "d": day})
        c.execute(sa.text("UPDATE invoice_balances SET allocated = allocated + 10 WHERE invoice_id = :i"), {"i": invoice})
    refused(client.post(f"/sales-orders/{so}/payments/{entry}/reverse", headers=w["acct"], json=REASON), 403,
            "Only an admin can reverse a posting whose author is not recorded")
    r = client.post(f"/sales-orders/{so}/payments/{entry}/reverse", headers=w["h"], json=REASON)
    assert (r.status_code, Decimal(r.json()["paid"])) == (200, 0)


# ---- receipts
def ordered(client, w, steel="100", bolt="400", price="10") -> dict:
    """An approved PO for steel at price and bolts at 1."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": steel, "unit_price": price}, {"item_id": w["bolt"], "qty": bolt, "unit_price": "1"}]})
    assert po.status_code == 201, po.text
    assert client.post(f"/purchase-orders/{po.json()['id']}/approve", headers=w["h"]).status_code == 200
    return po.json()


def receive(client, w, po, wh=None, h=None, **qty) -> dict:
    """Receives qty per item (steel=..., bolt=...) against po at wh (default the main warehouse): the receipt made."""
    lines = {l["item_id"]: l["id"] for l in po["lines"]}
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=h or w["h"], json={
        "warehouse_id": wh or w["wh"], "lines": [{"line_id": lines[w[k]], "qty": v} for k, v in qty.items()]})
    assert r.status_code == 200, r.text
    return client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()[-1]


def reverse_receipt(client, h, po, receipt, **body):
    return client.post(f"/purchase-orders/{po['id']}/receipts/{receipt['id']}/reverse", headers=h, json={**REASON, **body})


def test_every_receipt_is_recorded(client, world):
    w = world
    po = ordered(client, w)
    first = receive(client, w, po, steel="30", bolt="400")
    second = receive(client, w, po, steel="70")
    lines = {l["item_id"]: l["id"] for l in po["lines"]}
    today = first["posting_date"]
    ids = [l["id"] for r in (first, second) for l in r["lines"]]        # each line's own id (roadmap 1.9 returns name it)
    assert len(set(ids)) == 3
    assert client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json() == [            # can_reverse: the admin may (1.11)
        {"id": first["id"], "number": "GRN-00001", "warehouse_id": w["wh"], "posting_date": today, "value": "700.00",
         "status": "posted", "created_by": me(client, w["h"]), "payable_at_receipt": False, "can_reverse": True, "lines": [
             {"id": ids[0], "po_line_id": lines[w["steel"]], "item_id": w["steel"], "qty": "30.0000", "value": "300.00",
              "returned_qty": "0.0000"},
             {"id": ids[1], "po_line_id": lines[w["bolt"]], "item_id": w["bolt"], "qty": "400.0000", "value": "400.00",
              "returned_qty": "0.0000"}]},
        {"id": second["id"], "number": "GRN-00002", "warehouse_id": w["wh"], "posting_date": today, "value": "700.00",
         "status": "posted", "created_by": me(client, w["h"]), "payable_at_receipt": False, "can_reverse": True, "lines": [
             {"id": ids[2], "po_line_id": lines[w["steel"]], "item_id": w["steel"], "qty": "70.0000", "value": "700.00",
              "returned_qty": "0.0000"}]}]
    stock, entries = rows("PO_RECEIPT", po["id"])      # the stock and the books say the same
    assert sum(Decimal(r.value_delta) for r in stock) == sum(Decimal(e.debit) for e in entries) == 1400
    assert client.get(f"/purchase-orders/{po['id']}/receipts", headers=signup(client, "Other Co", "boss@other.com")
                      ).status_code == 404


def test_reversing_receipts_puts_stock_and_books_back_exactly(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    po = ordered(client, w)
    before = state(client, w)
    first = receive(client, w, po, steel="30", bolt="400")
    after_first = state(client, w)
    second = receive(client, w, po, steel="70")
    r = reverse_receipt(client, acct, po, second)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], [l["received_qty"] for l in r.json()["lines"]]) == \
           ("partially_received", ["30.0000", "400.0000"])
    assert state(client, w) == after_first                  # one receipt reversed, the other kept
    r = reverse_receipt(client, acct, po, first)
    assert (r.json()["status"], [l["received_qty"] for l in r.json()["lines"]]) == ("approved", ["0.0000", "0.0000"])
    assert state(client, w) == before
    assert [g["status"] for g in client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()] == \
           ["reversed", "reversed"]
    [a, _] = audited(client, w["h"], "reverse_receipt")
    assert (a["entity_id"], a["detail"]["receipt_id"], a["detail"]["number"], Decimal(a["detail"]["value"])) == \
           (po["id"], first["id"], "GRN-00001", 700)
    receive(client, w, po, steel="100", bolt="400")         # and the PO is received again
    assert client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()["status"] == "received"


def test_a_receipt_is_reversed_once_and_only_from_its_own_po(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    po, other = ordered(client, w), ordered(client, w)
    receipt = receive(client, w, po, steel="10")
    elsewhere = receive(client, w, other, steel="10")
    counts = posting_counts()
    for wrong in (elsewhere, {"id": 10 ** 9}):
        refused(reverse_receipt(client, acct, po, wrong), 404, "Receipt not found")
    assert posting_counts() == counts
    assert reverse_receipt(client, acct, po, receipt).status_code == 200
    counts = posting_counts()
    refused(reverse_receipt(client, acct, po, receipt), 409, "Already reversed")
    assert posting_counts() == counts
    outsider = signup(client, "Other Co", "boss@other.com")
    assert reverse_receipt(client, outsider, other, elsewhere).status_code == 404


def test_a_receipt_whose_stock_may_have_been_used_is_not_reversed(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    po = ordered(client, w)
    receipt = receive(client, w, po, steel="100", bolt="400")
    assert make_widgets(client, w)[1].status_code == 200   # production consumed steel and bolts since
    counts, before = posting_counts(), state(client, w)
    detail = refused(reverse_receipt(client, acct, po, receipt), 409, "Stock from this posting may already have been used")
    assert detail == {"item_id": w["steel"], "warehouse_id": w["wh"]}     # the first item checked, by id
    assert posting_counts() == counts and state(client, w) == before


def test_a_receipt_is_reversed_after_later_receipts_and_after_movements_that_were_reversed(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    other_wh = client.post("/warehouses", headers=w["h"], json={"code": "WEST", "name": "West"}).json()["id"]
    po = ordered(client, w)
    receipt = receive(client, w, po, steel="100", bolt="400")
    later = ordered(client, w, steel="50", bolt="1", price="12")
    receive(client, w, later, steel="50")                   # more steel in, at another price: no use of the first
    receive(client, w, later, wh=other_wh, bolt="1")
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["steel"], "qty": "5", "unit_price": "20"}]}).json()["id"]
    assert client.post(f"/sales-orders/{so}/confirm", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200      # steel left the warehouse
    refused(reverse_receipt(client, acct, po, receipt), 409, "Stock from this posting may already have been used")
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=acct, json=REASON).status_code == 200
    west = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": other_wh,
                       "lines": [{"item_id": w["bolt"], "qty": "1", "unit_price": "2"}]}).json()["id"]
    assert client.post(f"/sales-orders/{west}/confirm", headers=w["h"]).status_code == 200
    assert client.post(f"/sales-orders/{west}/ship", headers=w["h"]).status_code == 200   # another warehouse's bolts
    assert reverse_receipt(client, acct, po, receipt).status_code == 200
    # exactly as if it had never been received: only the later steel, at its own price, is left at the main warehouse
    s = state(client, w)
    assert s["stock"] == {(w["steel"], w["wh"]): (Decimal("50"), Decimal("600"))}
    assert (s["books"]["1200"], s["books"]["2200"]) == (600, -601)       # owed: 50 steel at 12 and the west bolt


def test_a_billed_receipt_is_reversed_only_after_its_bill(client, world):
    """Since 0.2.7 a receipt's quantity can be billed (a paid receipt is a billed one): its bill goes first, and then
    the receipt reverses exactly."""
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    po = ordered(client, w)
    receive(client, w, po, steel="30", bolt="400")
    second = receive(client, w, po, steel="70")
    steel = po["lines"][0]["id"]
    r = client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"], json={
        "vendor_ref": "INV-1", "bill_date": second["posting_date"], "lines": [{"line_id": steel, "qty": "80", "unit_price": "10"}]})
    assert r.status_code == 201, r.text
    counts = posting_counts()
    assert refused(reverse_receipt(client, acct, po, second), 409, "Reverse the supplier bills first") == \
           {"line_id": steel, "billed": "80.0000", "received_after": "30.0000"}
    assert posting_counts() == counts
    before = state(client, w)
    assert client.post(f"/purchase-orders/{po['id']}/bills/{r.json()['id']}/reverse", headers=acct,
                       json=REASON).status_code == 200
    assert reverse_receipt(client, acct, po, second).status_code == 200
    s = state(client, w)
    assert s["stock"][(w["steel"], w["wh"])] == (Decimal("30"), Decimal("300"))
    assert s["books"]["2200"] == -700 and s["books"]["2000"] == before["books"]["2000"] + 800 == 0


def test_the_receiver_cannot_reverse_their_own_receipt(client, world):
    w = world
    clerk = user(client, w, "wh@acme.com", "warehouse")
    po = ordered(client, w)
    receipt = receive(client, w, po, h=clerk, steel="10")
    assert reverse_receipt(client, clerk, po, receipt).status_code == 403       # no posting.reverse
    become("wh@acme.com", "accountant")
    refused(reverse_receipt(client, clerk, po, receipt), 403, "You cannot reverse your own posting")
    acct = user(client, w, "acct@acme.com", "accountant")
    assert reverse_receipt(client, acct, po, receipt).status_code == 200


@pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL: row locks")
def test_a_receipt_reversed_at_once_by_many_is_reversed_once(client, world):
    from concurrent.futures import ThreadPoolExecutor
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    po = ordered(client, w)
    receipt = receive(client, w, po, steel="100", bolt="400")
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(reverse_receipt, client, acct, po, receipt)
                                                        for _ in range(8)])
    assert codes == [200] + [409] * 7
    stock, _ = rows("PO_RECEIPT", po["id"])
    assert len([r for r in stock if r.reverses_id]) == 2
    assert state(client, w)["stock"] == {}


# ---- production
def reverse_completion(client, h, mo, **body):
    return client.post(f"/production-orders/{mo}/completion/reverse", headers=h, json={**REASON, **body})


def test_reversing_a_completion_puts_components_and_finished_goods_back(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    stock_up(client, w)
    before = state(client, w)
    mo, r = make_widgets(client, w)
    assert r.status_code == 200, r.text
    after = state(client, w)
    cost = r.json()["cost"]
    r = reverse_completion(client, acct, mo["id"])
    assert r.status_code == 200, r.text
    assert (r.json()["status"], Decimal(r.json()["cost"])) == ("released", 0)
    assert state(client, w) == before
    [a] = audited(client, w["h"], "reverse_completion")
    assert (a["entity"], a["entity_id"], a["detail"]["cost"]) == ("production_order", mo["id"], cost)
    assert client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"]).status_code == 200   # again
    assert state(client, w) == after
    assert reverse_completion(client, acct, mo["id"]).status_code == 200
    assert state(client, w) == before


def test_a_completion_is_reversed_once_and_not_after_its_goods_left(client, world):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    stock_up(client, w)
    mo, _ = make_widgets(client, w)
    so = shipped(client, w)                                 # 4 of the 10 widgets left the warehouse
    counts = posting_counts()
    detail = refused(reverse_completion(client, acct, mo["id"]), 409, "Stock from this posting may already have been used")
    assert detail == {"item_id": w["widget"], "warehouse_id": w["wh"]}
    assert posting_counts() == counts
    assert client.post(f"/sales-orders/{so}/shipment/reverse", headers=acct, json=REASON).status_code == 200
    # the widgets are back, and reserved again for the order (confirmed again): the completion cannot take them (1.1)
    refused(reverse_completion(client, acct, mo["id"]), 409, "Stock from this posting is reserved for sales orders")
    assert cancelled(client, w, so).status_code == 200
    assert reverse_completion(client, acct, mo["id"]).status_code == 200
    refused(reverse_completion(client, acct, mo["id"]), 409, "Cannot reverse the completion of an order in status released")
    draft = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"],
                                                                    "qty": "1"}).json()["id"]
    refused(reverse_completion(client, acct, draft), 409, "Cannot reverse the completion of an order in status draft")
    clerk = user(client, w, "wh@acme.com", "warehouse")    # who completed it may not reverse it
    mo, _ = make_widgets(client, {**w, "h": clerk})
    assert reverse_completion(client, clerk, mo["id"]).status_code == 403
    become("wh@acme.com", "accountant")
    refused(reverse_completion(client, clerk, mo["id"]), 403, "You cannot reverse your own posting")


# ---- all of them
def test_reversing_every_posting_in_turn_brings_the_company_back_to_where_it_started(client, world):
    """Acceptance (roadmap 0.2.6): a reversal restores stock, value and the books exactly; the ledger reconciles and GL
    inventory equals the stock value after every step (state() checks both)."""
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    steps = [state(client, w)]
    po = ordered(client, w)
    receipt = receive(client, w, po, steel="100", bolt="400")
    steps.append(state(client, w))
    bill = bill_received(client, w, po["id"])
    steps.append(state(client, w))
    mo, r = make_widgets(client, w)
    assert r.status_code == 200
    steps.append(state(client, w))
    so = shipped(client, w)
    steps.append(state(client, w))
    pay(client, w["h"], f"/purchase-orders/{po['id']}/payments", "500")
    [payment] = client.get(f"/purchase-orders/{po['id']}/payments", headers=w["h"]).json()

    def undo_completion():   # the order, confirmed again, holds the widgets: cancelled first, they are free (1.1)
        assert cancelled(client, w, so).status_code == 200
        return reverse_completion(client, acct, mo["id"])

    for undo in (lambda: client.post(f"/purchase-orders/{po['id']}/payments/{payment['id']}/reverse", headers=acct, json=REASON),
                 lambda: client.post(f"/sales-orders/{so}/shipment/reverse", headers=acct, json=REASON),
                 undo_completion,
                 lambda: client.post(f"/purchase-orders/{po['id']}/bills/{bill['id']}/reverse", headers=acct, json=REASON),
                 lambda: reverse_receipt(client, acct, po, receipt)):
        assert undo().status_code == 200
        assert state(client, w) == steps.pop()
    assert not steps
