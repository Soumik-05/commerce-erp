"""Returns to vendor and supplier debit notes (roadmap 1.9). Goods go back against a PO's goods receipt lines, numbered
RV-26-27-000001, from any warehouse of the company (a quarantine too) at that warehouse's moving-average cost; never
more than the receipt line less its earlier returns, never reserved stock. The part not yet billed clears GRNI at the
receipt price (Dr 2200 / Cr 1200, the difference to 5100) and stops being billable; the billed part raises a debit note
DN-26-27-000001 (Dr 2000 at the bill price plus the input GST in proportion, beyond what is still owed Dr 1500 Supplier
Advances / Cr 1200 at cost / Cr 1401-1403 in the bill's split, the difference to 5100). After 30 November following the
bill's financial year a debit note is value-only. Debit notes stand."""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, assert_vendor_returns_reconcile, gstin, signup, user

REASON = "wrong grade delivered"
NOT_BILLABLE = "Bill exceeds received, unbilled quantity"


@pytest.fixture
def shop(client, books_at):
    """A Maharashtra company on 2026-12-16: chips (5 %) and nuts (18 %), a main warehouse, a spare one and a returns
    quarantine (not for sale), a registered supplier in its state and one in Karnataka, a customer, and a purchaser,
    an accountant and a warehouse clerk."""
    books_at("2026-12-16T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "CHIPS": mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5",
                                        "hsn_code": "2005", "sale_price": "20"}),
         "NUTS": mk("/items", {"sku": "NUTS", "name": "Cashew nuts", "kind": "raw", "gst_rate": "18", "hsn_code": "0801"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "spare": mk("/warehouses", {"code": "SPARE", "name": "Spare"}),
         "q": mk("/warehouses", {"code": "QUAR", "name": "Returns quarantine", "sellable": False}),
         "pune": mk("/partners", {"kind": "vendor", "name": "Pune Snacks", "gstin": gstin("27", "PQRST6789K")}),
         "ka": mk("/partners", {"kind": "vendor", "name": "Karnataka Mills", "gstin": gstin("29")}),
         "cust": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27"})}
    w["buyer"] = user(client, w, "buyer@acme.com", "purchaser")
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    w["clerk"] = user(client, w, "clerk@acme.com", "warehouse")
    return w


def bought(client, w, lines: dict, vendor="pune", wh=None, day=None) -> tuple[dict, dict]:
    """A PO from vendor of these lines ({sku: (qty, price)}), approved and received whole at wh (default MAIN), dated
    day: the PO and its receipt."""
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w[vendor], "lines": [
        {"item_id": w[s], "qty": q, "unit_price": p} for s, (q, p) in lines.items()]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": wh or w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]],
        **({"posting_date": day} if day else {})})
    assert r.status_code == 200, r.text
    return po, client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()[-1]


def billed(client, w, po, price=None, day=None, ref=None, qty=None) -> dict:
    """Bills the PO's lines (qty each, default what is billable) at price (default the PO's), dated day."""
    lines = client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()["lines"]
    body = {"vendor_ref": ref or f"INV-{po['id']}", "bill_date": day or "2026-12-16", "lines": [
        {"line_id": l["id"], "unit_price": price or l["unit_price"],
         "qty": qty or str(D(l["received_qty"]) - D(l["returned_qty"]) - D(l["billed_qty"]) + D(l["debited_qty"]))}
        for l in lines], **({"posting_date": day} if day else {})}
    r = client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"], json=body)
    assert r.status_code == 201, r.text
    return r.json()


def send_back(client, w, po, receipt, qtys: dict, h=None, key=None, **extra):
    """POSTs a return of these quantities ({sku: qty}) of the receipt's lines; the answer."""
    line = {l["item_id"]: l["id"] for l in receipt["lines"]}
    return client.post(f"/purchase-orders/{po['id']}/returns",
                       headers={**(h or w["h"]), **({"Idempotency-Key": key} if key else {})},
                       json={"lines": [{"receipt_line_id": line[w[s]], "qty": q} for s, q in qtys.items()],
                             "reason": REASON, **extra})


def ok(r, status=201):
    assert r.status_code == status, r.text
    return r.json()


def refused(r, status, error):
    assert (r.status_code, r.json().get("error")) == (status, error), r.text
    return r.json()["detail"]


def stock(client, w) -> dict:
    """{(sku, warehouse code): (qty, value)} of the stock rows (no report gives them per warehouse)."""
    from app.core.db import engine
    with engine.connect() as c:
        rows = c.execute(sa.text("SELECT i.sku, w.code, b.qty, b.value FROM stock_balances b JOIN items i ON i.id = b.item_id "
                                 "JOIN warehouses w ON w.id = b.warehouse_id")).all()
    return {(sku, code): (D(str(q)).quantize(D("0.0001")), D(str(v)).quantize(D("0.01"))) for sku, code, q, v in rows}


def books(client, w) -> dict:
    rows = {r["code"]: D(r["balance"]) for r in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"]}
    assert sum(rows.values(), D("0")) == 0
    return rows


def consistent(client, w):
    """Stock reconciles and equals 1200; GRNI, payables and supplier advances equal their accounts; every return and
    debit note matches its postings."""
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]
    b = books(client, w)
    assert b.get("1200", D("0")) == sum((v for _, v in stock(client, w).values()), D("0"))
    grni = client.get("/reports/grni", headers=w["h"]).json()
    assert D(grni["total"]) == D(grni["account_balance"]) == -b.get("2200", D("0"))
    pay = client.get("/reports/payables", headers=w["h"]).json()
    assert D(pay["total"]) == D(pay["account_balance"]) == -b.get("2000", D("0"))
    adv = client.get("/reports/supplier-advances", headers=w["h"]).json()
    assert adv["matches"] and D(adv["total"]) == b.get("1500", D("0"))
    assert_vendor_returns_reconcile()


def po_now(client, w, po) -> dict:
    return client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()


def test_goods_not_yet_billed_go_back_out_of_grni_and_stop_being_billable(client, shop):
    """10 chips received at 10.00; 4 go back before the bill: RV-26-27-000001 from the receipt's warehouse at 40.00,
    Dr 2200 / Cr 1200 40.00, no debit note. Only 6 can then be billed."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    r = ok(send_back(client, w, po, rec, {"CHIPS": "4"}, h=w["buyer"]))
    assert (r["number"], r["warehouse_id"], r["value"], r["grni_value"], r["status"], r["debit_note"]) == \
        ("RV-26-27-000001", w["wh"], "40.00", "40.00", "posted", None)
    assert [(l["qty"], l["value"], l["unbilled_qty"], l["grni_value"]) for l in r["lines"]] == \
        [("4.0000", "40.00", "4.0000", "40.00")]
    assert (r["po"]["lines"][0]["returned_qty"], r["po"]["lines"][0]["debited_qty"]) == ("4.0000", "0.0000")
    assert stock(client, w)[("CHIPS", "MAIN")] == (D(6), D("60.00"))
    b = books(client, w)
    assert (b["2200"], b["1200"], b.get("5100", D(0))) == (D("-60.00"), D("60.00"), D(0))
    lines = po_now(client, w, po)["lines"]
    too_many = client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"], json={
        "vendor_ref": "INV-1", "bill_date": "2026-12-16", "lines": [{"line_id": lines[0]["id"], "qty": "10", "unit_price": "10"}]})
    assert refused(too_many, 409, NOT_BILLABLE) == {"line_id": lines[0]["id"], "billable": "6.0000"}
    bill = billed(client, w, po)
    assert (bill["value"], bill["variance"]) == ("63.00", "0.00")              # 6 at 10 plus 5 % GST
    assert po_now(client, w, po)["cycle"] == "billed"
    consistent(client, w)
    listed = ok(client.get(f"/purchase-orders/{po['id']}/returns", headers=w["clerk"]), 200)  # purchase.read
    assert [x["number"] for x in listed] == ["RV-26-27-000001"]
    assert ok(client.get(f"/vendor-returns/{r['id']}", headers=w["h"]), 200)["po_number"] == po["number"]


def test_stock_leaves_at_the_warehouse_average_and_the_difference_goes_to_price_variance(client, shop):
    """Q1: 10 chips at 10.00 and 10 at 12.00 in MAIN average 11.00. Returning 5 of the first receipt takes 55.00 of
    stock; GRNI moves at that receipt's price, 50.00; the 5.00 difference is Dr 5100."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    bought(client, w, {"CHIPS": ("10", "12.00")})
    r = ok(send_back(client, w, po, rec, {"CHIPS": "5"}))
    assert (r["value"], r["grni_value"]) == ("55.00", "50.00")
    assert stock(client, w)[("CHIPS", "MAIN")] == (D(15), D("165.00"))
    b = books(client, w)
    assert (b["2200"], b["1200"], b["5100"]) == (D("-170.00"), D("165.00"), D("5.00"))
    rest = billed(client, w, po)                                              # the other 5 clear the rest of GRNI
    assert rest["lines"][0]["grni_value"] == "50.00"
    consistent(client, w)


def test_billed_goods_raise_a_debit_note_that_reverses_input_gst_in_the_bills_split(client, shop):
    """10 chips billed at 10.10 (1 % over the PO price, within the limits), 5 % GST intra-state: 101.00 + 2.53 + 2.53.
    4 go back: DN-26-27-000001 takes 40.40 + 1.01 + 1.01 = 42.42 off AP; the stock left at 40.00, so 5100 gets the
    0.40 back (Cr); Input CGST and SGST drop by 1.01 each. What may be paid drops to 64.64; the bill and the return now
    stand."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    bill = billed(client, w, po, price="10.10")
    assert (bill["value"], bill["cgst_total"], bill["variance"]) == ("106.06", "2.53", "1.00")
    r = ok(send_back(client, w, po, rec, {"CHIPS": "4"}))
    dn = r["debit_note"]
    assert (dn["number"], dn["net_total"], dn["cgst_total"], dn["sgst_total"], dn["igst_total"], dn["total"], dn["cost"],
            dn["variance"], dn["ap_amount"], dn["advance_amount"], dn["gst_reversed"], dn["gst_note"]) == \
        ("DN-26-27-000001", "40.40", "1.01", "1.01", "0.00", "42.42", "40.00", "-0.40", "42.42", "0.00", True, None)
    assert [(l["bill_id"], l["qty"], l["unit_price"], l["value"], l["supply"], l["gst_rate"]) for l in dn["lines"]] == \
        [(bill["id"], "4.0000", "10.10", "40.40", "intra", "5.00")]
    assert (r["value"], r["grni_value"], r["lines"][0]["unbilled_qty"]) == ("40.00", "0.00", "0.0000")
    b = books(client, w)
    assert (b["2000"], b["1401"], b["1402"], b["1200"], b["5100"]) == \
        (D("-63.64"), D("1.52"), D("1.52"), D("60.00"), D("0.60"))
    assert (r["po"]["debited"], r["po"]["advanced"]) == ("42.42", "0.00")
    [row] = client.get("/reports/payables", headers=w["h"]).json()["lines"]
    assert (row["amount"], row["debited"], row["paid"], row["open"]) == ("106.06", "42.42", "0.00", "63.64")
    too_much = client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "63.65"})
    assert refused(too_much, 409, "Payment must be positive and not exceed the amount due") == {"due": "63.64"}
    ok(client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": "63.64"}), 200)
    assert po_now(client, w, po)["cycle"] == "paid"
    refused(client.post(f"/purchase-orders/{po['id']}/bills/{bill['id']}/reverse", headers=w["acct"],
                        json={"reason": "keyed twice"}), 409, "This bill has debit notes: it stands")
    refused(client.post(f"/purchase-orders/{po['id']}/returns/{r['id']}/reverse", headers=w["acct"],
                        json={"reason": "keyed twice"}), 409, "This return has a debit note: it stands")
    gst = client.get("/reports/gst", headers=w["h"], params={"from": "2026-12-01", "to": "2026-12-31"}).json()
    assert gst["matches"]
    assert [(x["rate"], x["supply"], x["taxable"], x["cgst"]) for x in gst["debit_notes"]["rows"]] == \
        [("5.00", "intra", "40.40", "1.01")]
    assert (gst["input"]["totals"]["cgst"], gst["debit_notes"]["totals"]["cgst"], gst["input_net"]["cgst"]) == \
        ("2.53", "1.01", "1.52")
    consistent(client, w)


def test_the_debit_note_completing_a_bill_line_takes_the_rest_of_its_igst(client, shop):
    """3 nuts from Karnataka at 0.35, 18 % IGST: 1.05 + 0.19. Returned one at a time, the notes reverse 0.06, 0.06 and
    0.07 of IGST: exactly the bill's, CGST and SGST untouched."""
    w = shop
    po, rec = bought(client, w, {"NUTS": ("3", "0.35")}, vendor="ka")
    bill = billed(client, w, po)
    assert (bill["igst_total"], bill["cgst_total"]) == ("0.19", "0.00")
    notes = [ok(send_back(client, w, po, rec, {"NUTS": "1"}))["debit_note"] for _ in range(3)]
    assert [(n["number"], n["net_total"], n["igst_total"], n["cgst_total"]) for n in notes] == [
        ("DN-26-27-000001", "0.35", "0.06", "0.00"), ("DN-26-27-000002", "0.35", "0.06", "0.00"),
        ("DN-26-27-000003", "0.35", "0.07", "0.00")]
    b = books(client, w)
    assert (b.get("1403", D(0)), b.get("2000", D(0))) == (D(0), D(0))
    assert po_now(client, w, po)["lines"][0]["debited_qty"] == "3.0000"
    refused(send_back(client, w, po, rec, {"NUTS": "1"}), 409,
            "Return exceeds what this receipt line received less earlier returns")
    consistent(client, w)


@pytest.mark.parametrize("paid, ap, advance", [("106.06", "0.00", "42.42"), ("80.00", "26.06", "16.36")])
def test_on_a_paid_bill_what_the_note_takes_beyond_what_is_owed_is_a_supplier_advance(client, shop, paid, ap, advance):
    """The supplier was paid; the debit note's 42.42 first comes off what the bill still owes and the rest is taken
    back from the payment on it: money the supplier owes back, Dr 1500 Supplier Advances, the payment's unallocated
    part, listed by /reports/supplier-advances (roadmap 1.10)."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po, price="10.10")
    ok(client.post(f"/purchase-orders/{po['id']}/payments", headers=w["h"], json={"amount": paid}), 200)
    dn = ok(send_back(client, w, po, rec, {"CHIPS": "4"}))["debit_note"]
    assert (dn["ap_amount"], dn["advance_amount"]) == (ap, advance)
    assert books(client, w)["1500"] == D(advance)
    report = client.get("/reports/supplier-advances", headers=w["acct"]).json()
    assert [(x["vendor"], x["unallocated"], [(p["number"], p["amount"], p["unallocated"]) for p in x["payments"]])
            for x in report["vendors"]] == [("Pune Snacks", advance, [("PV-26-27-000001", paid, advance)])]
    assert (report["total"], report["account_balance"], report["matches"]) == (advance, advance, True)
    assert (po_now(client, w, po)["debited"], po_now(client, w, po)["advanced"]) == ("42.42", advance)
    consistent(client, w)


def test_after_30_november_following_the_bills_year_a_debit_note_is_value_only(client, shop):
    """A bill of March 2026 (financial year 2025-26): a debit note dated 30 November 2026 still reverses its GST; one
    dated 1 December takes only the net amount off what is owed, leaves input GST as it was, and says so."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")}, day="2026-03-10")
    billed(client, w, po, day="2026-03-12")
    first = ok(send_back(client, w, po, rec, {"CHIPS": "2"}, posting_date="2026-11-30"))["debit_note"]
    assert (first["total"], first["cgst_total"], first["gst_reversed"], first["gst_note"]) == ("21.00", "0.50", True, None)
    late = ok(send_back(client, w, po, rec, {"CHIPS": "2"}, posting_date="2026-12-01"))["debit_note"]
    assert (late["net_total"], late["tax_total"], late["total"], late["ap_amount"], late["gst_reversed"]) == \
        ("20.00", "0.00", "20.00", "20.00", False)
    assert late["gst_note"].startswith("Input GST is not reversed") and "section 34(2)" in late["gst_note"]
    assert late["lines"][0]["gst_reversed"] is False
    b = books(client, w)
    assert (b["1401"], b["1402"], b["2000"]) == (D("2.00"), D("2.00"), D("-64.00"))     # 105 - 21 - 20
    note = ok(client.get(f"/debit-notes/{late['id']}", headers=w["h"]), 200)
    assert note["gst_note"] == late["gst_note"] and note["lines"][0]["bill_date"] == "2026-03-12"
    consistent(client, w)


def test_a_return_is_refused_beyond_its_receipt_line_and_for_lines_not_on_the_po(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    other, other_rec = bought(client, w, {"CHIPS": ("5", "10.00")})
    ok(send_back(client, w, po, rec, {"CHIPS": "6"}))
    assert refused(send_back(client, w, po, rec, {"CHIPS": "5"}), 409,
                   "Return exceeds what this receipt line received less earlier returns") == {
        "receipt_line_id": rec["lines"][0]["id"], "received": "10.0000", "returned": "6.0000", "returnable": "4.0000"}
    line = other_rec["lines"][0]["id"]
    body = {"lines": [{"receipt_line_id": line, "qty": "1"}], "reason": REASON}
    r = client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json=body)
    assert (r.status_code, r.json()["error"]) == (422, f"Receipt line {line} is not on this PO")
    twice = {"lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": "1"}] * 2, "reason": REASON}
    assert client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json=twice).status_code == 422
    for bad in ({"qty": "0"}, {"qty": "-1"}, {"reason": "x"}):
        b = {"lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": bad.get("qty", "1")}],
             "reason": bad.get("reason", REASON)}
        assert client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json=b).status_code == 422
    consistent(client, w)


def test_a_return_never_takes_reserved_stock(client, shop):
    """8 of 10 chips are reserved for a confirmed order: 4 cannot go back (409), 2 can."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                                                           "lines": [{"item_id": w["CHIPS"], "qty": "8", "unit_price": "20"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    detail = refused(send_back(client, w, po, rec, {"CHIPS": "4"}), 409, "Insufficient stock")
    assert (detail["required"], detail["available"]) == ("4.0000", "2.0000")
    ok(send_back(client, w, po, rec, {"CHIPS": "2"}))
    consistent(client, w)


def test_goods_go_back_from_any_warehouse_named_a_quarantine_too_and_never_another_companys(client, shop):
    """Receipts at two warehouses need the warehouse named; goods may leave from a non-sellable quarantine; another
    company's warehouse is not found."""
    w = shop
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["pune"], "lines": [
        {"item_id": w["CHIPS"], "qty": "10", "unit_price": "10"}]}).json()
    ok(client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]), 200)
    line = po["lines"][0]["id"]
    for wh in (w["wh"], w["q"]):
        ok(client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
            "warehouse_id": wh, "lines": [{"line_id": line, "qty": "5"}]}), 200)
    main, quar = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    both = {"lines": [{"receipt_line_id": main["lines"][0]["id"], "qty": "1"},
                      {"receipt_line_id": quar["lines"][0]["id"], "qty": "1"}], "reason": REASON}
    r = client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json=both)
    assert (r.status_code, r.json()["error"]) == (422, "These receipts were received at different warehouses: name "
                                                       "the warehouse the goods leave from")
    r = ok(client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json={**both, "warehouse_id": w["q"]}))
    assert (r["warehouse_id"], r["value"]) == (w["q"], "20.00")
    assert stock(client, w)[("CHIPS", "QUAR")] == (D(3), D("30.00"))
    h2 = signup(client, company="Other Co", email="admin@other.com")
    theirs = client.post("/warehouses", headers=h2, json={"code": "THEIRS", "name": "Theirs"}).json()["id"]
    r = client.post(f"/purchase-orders/{po['id']}/returns", headers=w["h"], json={**both, "warehouse_id": theirs})
    assert r.status_code == 404
    consistent(client, w)


def test_billed_quantity_still_on_a_held_bill_cannot_go_back_until_the_bill_is_decided(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    lines = po_now(client, w, po)["lines"]
    held = ok(client.post(f"/purchase-orders/{po['id']}/bills", headers=w["h"], json={
        "vendor_ref": "INV-H", "bill_date": "2026-12-16",
        "lines": [{"line_id": lines[0]["id"], "qty": "10", "unit_price": "12"}]}))
    assert held["status"] == "held"
    detail = refused(send_back(client, w, po, rec, {"CHIPS": "4"}), 409,
                     "Part of this quantity is on a held bill: approve or reject it first")
    assert detail["on_held_bills"] == "4.0000"
    ok(client.post(f"/purchase-orders/{po['id']}/bills/{held['id']}/reject", headers=w["h"], json={"reason": "wrong price"}), 200)
    assert ok(send_back(client, w, po, rec, {"CHIPS": "4"}))["debit_note"] is None
    consistent(client, w)


def test_a_return_without_a_debit_note_is_reversed_whole_by_someone_else_and_its_receipt_stays(client, shop):
    """A purchaser's return is reversed by the accountant: the stock comes back at the value it left with, GRNI is open
    again, nothing counts as returned. The receipt cannot be reversed while it has a return; after, it can."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    r = ok(send_back(client, w, po, rec, {"CHIPS": "4"}, h=w["buyer"]))
    refused(client.post(f"/purchase-orders/{po['id']}/receipts/{rec['id']}/reverse", headers=w["acct"],
                        json={"reason": "wrong PO"}), 409, "This receipt has returns to vendor")
    path = f"/purchase-orders/{po['id']}/returns/{r['id']}/reverse"
    assert client.post(path, headers=w["buyer"], json={"reason": "keyed twice"}).status_code == 403   # no posting.reverse
    after = ok(client.post(path, headers=w["acct"], json={"reason": "keyed twice"}), 200)
    assert after["lines"][0]["returned_qty"] == "0.0000"
    refused(client.post(path, headers=w["acct"], json={"reason": "keyed twice"}), 409, "Already reversed")
    assert stock(client, w)[("CHIPS", "MAIN")] == (D(10), D("100.00"))
    assert books(client, w)["2200"] == D("-100.00")
    assert client.get(f"/vendor-returns/{r['id']}", headers=w["h"]).json()["status"] == "reversed"
    consistent(client, w)
    ok(client.post(f"/purchase-orders/{po['id']}/receipts/{rec['id']}/reverse", headers=w["acct"],
                   json={"reason": "wrong PO"}), 200)
    refused(send_back(client, w, po, rec, {"CHIPS": "1"}), 409, "This receipt is reversed")
    consistent(client, w)


def test_only_purchasing_creates_a_return(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    for h in (w["acct"], w["clerk"]):
        assert send_back(client, w, po, rec, {"CHIPS": "1"}, h=h).status_code == 403
    sales = user(client, w, "sales@acme.com", "sales")
    assert client.get(f"/purchase-orders/{po['id']}/returns", headers=sales).status_code == 403
    assert client.get("/reports/supplier-advances", headers=w["buyer"]).status_code == 403     # reports.read
    ok(send_back(client, w, po, rec, {"CHIPS": "1"}, h=w["buyer"]))


def test_the_idempotency_key_makes_a_retried_return_one_return(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po)
    first = ok(send_back(client, w, po, rec, {"CHIPS": "2"}, key="rv-1"))
    assert ok(send_back(client, w, po, rec, {"CHIPS": "2"}, key="rv-1")) == first
    assert send_back(client, w, po, rec, {"CHIPS": "3"}, key="rv-1").status_code == 422
    assert [x["number"] for x in client.get(f"/purchase-orders/{po['id']}/returns", headers=w["h"]).json()] == \
        ["RV-26-27-000001"]
    assert po_now(client, w, po)["lines"][0]["returned_qty"] == "2.0000"
    consistent(client, w)


def test_the_suppliers_credit_note_number_is_recorded_once(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po)
    dn = ok(send_back(client, w, po, rec, {"CHIPS": "2"}))["debit_note"]
    path = f"/debit-notes/{dn['id']}/supplier-credit-note"
    assert client.post(path, headers=w["buyer"], json={"ref": "PS/CN/77"}).status_code == 403    # finance.write
    got = ok(client.post(path, headers=w["acct"], json={"ref": "PS/CN/77"}), 200)
    assert (got["supplier_credit_ref"], got["supplier"]["name"], got["company"]["gstin"] is not None) == \
        ("PS/CN/77", "Pune Snacks", True)
    assert refused(client.post(path, headers=w["acct"], json={"ref": "PS/CN/78"}), 409,
                   "The supplier's credit note is already recorded") == {"supplier_credit_ref": "PS/CN/77"}
    assert [n["number"] for n in client.get("/debit-notes", headers=w["h"]).json()] == ["DN-26-27-000001"]
    audit = client.get("/reports/audit", headers=w["h"], params={"limit": 500}).json()
    assert any(a["action"] == "supplier_credit_note" and a["detail"]["ref"] == "PS/CN/77" for a in audit)


def test_another_companys_returns_and_debit_notes_are_not_found(client, shop):
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po)
    r = ok(send_back(client, w, po, rec, {"CHIPS": "2"}))
    h2 = signup(client, company="Other Co", email="admin@other.com")
    vendor = client.post("/partners", headers=h2, json={"kind": "vendor", "name": "Theirs", "state_code": "27"}).json()["id"]
    theirs = client.post("/purchase-orders", headers=h2, json={"vendor_id": vendor, "lines": [
        {"item_id": client.post("/items", headers=h2, json={"sku": "X", "name": "X", "kind": "raw", "gst_rate": "5"}).json()["id"],
         "qty": "1", "unit_price": "1"}]}).json()
    for path in (f"/purchase-orders/{po['id']}/returns", f"/vendor-returns/{r['id']}",
                 f"/debit-notes/{r['debit_note']['id']}"):
        assert client.get(path, headers=h2).status_code == 404, path
    assert client.post(f"/purchase-orders/{po['id']}/returns", headers=h2, json={
        "lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": "1"}], "reason": REASON}).status_code == 404
    r2 = client.post(f"/purchase-orders/{theirs['id']}/returns", headers=h2, json={
        "lines": [{"receipt_line_id": rec["lines"][0]["id"], "qty": "1"}], "reason": REASON})
    assert r2.status_code == 422
    assert client.post(f"/purchase-orders/{po['id']}/returns/{r['id']}/reverse", headers=h2,
                       json={"reason": "not ours"}).status_code == 404
    assert client.post(f"/debit-notes/{r['debit_note']['id']}/supplier-credit-note", headers=h2,
                       json={"ref": "X"}).status_code == 404
    assert client.get("/reports/supplier-advances", headers=h2).json()["vendors"] == []
    assert client.get("/debit-notes", headers=h2).json() == []


def test_the_database_refuses_changed_returns_and_debit_notes(client, shop):
    if not ON_PG:
        pytest.skip("triggers are PostgreSQL's")
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po, qty="5")
    r = ok(send_back(client, w, po, rec, {"CHIPS": "7"}))            # 5 unbilled, 2 billed: a debit note
    dn = r["debit_note"]
    from app.core.db import engine
    for sql in ("UPDATE vendor_returns SET value = 0 WHERE id = :r",
                "UPDATE vendor_returns SET status = 'reversed' WHERE id = :r",      # it has a debit note
                "DELETE FROM vendor_returns WHERE id = :r",
                "UPDATE vendor_return_lines SET qty = 1 WHERE return_id = :r",
                "DELETE FROM vendor_return_lines WHERE return_id = :r",
                "INSERT INTO vendor_return_lines (tenant_id, return_id, receipt_line_id, po_line_id, item_id, qty, value, "
                "unbilled_qty, unbilled_value, grni_value, ledger_id) SELECT tenant_id, return_id, receipt_line_id, "
                "po_line_id, item_id, 4, value, 0, 0, 0, ledger_id FROM vendor_return_lines WHERE return_id = :r",
                "UPDATE supplier_debit_notes SET total = 0 WHERE return_id = :r",
                "DELETE FROM supplier_debit_notes WHERE return_id = :r",
                "UPDATE supplier_debit_note_lines SET qty = 1 WHERE note_id = :n",
                "DELETE FROM supplier_debit_note_lines WHERE note_id = :n",
                "INSERT INTO supplier_debit_note_lines (tenant_id, note_id, return_line_id, bill_id, bill_line_id, "
                "po_line_id, item_id, qty, unit_price, value, cost, gst_rate, supply, cgst, sgst, igst, gst_reversed) "
                "SELECT tenant_id, note_id, return_line_id, bill_id, bill_line_id, po_line_id, item_id, 4, unit_price, "
                "0, 0, gst_rate, supply, 0, 0, 0, true FROM supplier_debit_note_lines WHERE note_id = :n"):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text(sql), {"r": r["id"], "n": dn["id"]})
            c.commit()
    with engine.connect() as c:                                         # recorded once, by the trigger's leave
        c.execute(sa.text("UPDATE supplier_debit_notes SET supplier_credit_ref = 'CN-1' WHERE id = :n"), {"n": dn["id"]})
        c.commit()
    with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
        c.execute(sa.text("UPDATE supplier_debit_notes SET supplier_credit_ref = 'CN-2' WHERE id = :n"), {"n": dn["id"]})
        c.commit()
    consistent(client, w)


@pytest.mark.skipif(not (os.getenv("TEST_DATABASE_URL") or "").startswith("postgresql"), reason="needs PostgreSQL")
def test_returns_of_one_receipt_line_at_once_never_send_back_more_than_received(client, shop):
    """Returns lock the PO first, so each sees the others: of four returns of 4 of a receipt line of 10 at once, two
    fit."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00")})
    billed(client, w, po, qty="6")
    with ThreadPoolExecutor(4) as ex:
        answers = [f.result() for f in [ex.submit(send_back, client, w, po, rec, {"CHIPS": "4"}) for _ in range(4)]]
    assert sorted(r.status_code for r in answers) == [201, 201, 409, 409]
    assert {r.json()["error"] for r in answers if r.status_code == 409} == \
        {"Return exceeds what this receipt line received less earlier returns"}
    assert sorted(r.json()["number"] for r in answers if r.status_code == 201) == ["RV-26-27-000001", "RV-26-27-000002"]
    consistent(client, w)


def test_a_receipt_lists_what_each_of_its_lines_sent_back(client, shop):
    """GET .../receipts: each line's returned_qty, what posted returns sent back of it (the Return goods screen limits
    a return to received less that); a reversed return gives it back."""
    w = shop
    po, rec = bought(client, w, {"CHIPS": ("10", "10.00"), "NUTS": ("2", "5.00")})
    sent = lambda: [(l["item_id"], l["returned_qty"]) for l in
                    client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()[0]["lines"]]
    assert sent() == [(w["CHIPS"], "0.0000"), (w["NUTS"], "0.0000")]
    r = ok(send_back(client, w, po, rec, {"CHIPS": "4"}))
    ok(send_back(client, w, po, rec, {"CHIPS": "1.5", "NUTS": "2"}))
    assert sent() == [(w["CHIPS"], "5.5000"), (w["NUTS"], "2.0000")]
    ok(client.post(f"/purchase-orders/{po['id']}/returns/{r['id']}/reverse", headers=w["acct"],
                   json={"reason": "counted wrong"}), 200)
    assert sent() == [(w["CHIPS"], "1.5000"), (w["NUTS"], "2.0000")]
