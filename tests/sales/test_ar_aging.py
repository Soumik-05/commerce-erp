"""GET /reports/ar-aging (roadmap 1.8): what customers owe as of any day, by customer and by invoice, in buckets of days
past the invoice's due date (not_due, 0_30 from the due date itself, 31_60, 61_90, over_90), advances beside them; the
bucket totals equal 1100 and the advances 2300 as of that day, and asking for a past day gives what the report said
on that day. format=csv: the same for a spreadsheet, text cells never read as formulas."""
import csv
import io
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from tests.conftest import gstin, signup, user

KA = gstin("29")


@pytest.fixture
def shop(client, books_at):
    """A Maharashtra company on 2026-08-01 with chips (5 %) and nuts (18 %), 50 of each at 10; Mumbai Mart (terms 10
    days, same state) and Bengaluru Foods (terms 0, Karnataka); an accountant."""
    books_at("2026-08-01T06:00:00+00:00")
    h = signup(client)
    mk = lambda path, body: client.post(path, headers=h, json=body).json()["id"]
    w = {"h": h, "books_at": books_at,
         "CHIPS": mk("/items", {"sku": "CHIPS", "name": "Potato chips", "kind": "raw", "gst_rate": "5"}),
         "NUTS": mk("/items", {"sku": "NUTS", "name": "Cashew nuts", "kind": "raw", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "Supplier", "state_code": "27"}),
         "mh": mk("/partners", {"kind": "customer", "name": "Mumbai Mart", "state_code": "27", "payment_terms_days": 10}),
         "ka": mk("/partners", {"kind": "customer", "name": "Bengaluru Foods", "gstin": KA, "payment_terms_days": 0})}
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w[s], "qty": "50", "unit_price": "10"} for s in ("CHIPS", "NUTS")]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": w["wh"], "lines": [
        {"line_id": ln["id"], "qty": ln["qty"]} for ln in po["lines"]]}).status_code == 200
    w["acct"] = user(client, w, "acct@acme.com", "accountant")
    return w


def on(w, day: str):
    w["books_at"](f"{day}T06:00:00+00:00")


def invoiced(client, w, customer, sku, qty, price="100"):
    """An order shipped whole and invoiced today: (order, shipment, invoice)."""
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w[customer], "warehouse_id": w["wh"], "lines": [
        {"item_id": w[sku], "qty": qty, "unit_price": price}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    s = client.post(f"/sales-orders/{so['id']}/shipments", headers=w["h"], json={
        "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in so["lines"]]}).json()
    inv = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/invoice", headers=w["h"])
    assert inv.status_code == 201, inv.text
    return so, s, inv.json()


def receipt(client, w, customer, amount, allocations):
    r = client.post("/receipts", headers=w["h"], json={"customer_id": w[customer], "amount": amount, "method": "bank",
                                                       "allocations": allocations})
    assert r.status_code == 201, r.text
    return r.json()


def credited(client, w, so, s, qty):
    r = client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=w["h"], json={
        "lines": [{"line_id": s["lines"][0]["id"], "qty": qty}], "reason": "damaged in transit"})
    assert r.status_code == 201, r.text
    n = client.post(f"/sales-orders/{so['id']}/returns/{r.json()['id']}/credit-note", headers=w["h"])
    assert n.status_code == 201, n.text
    return n.json()


def aging(client, h, **params):
    r = client.get("/reports/ar-aging", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def balance(client, w, code, as_of=None) -> D:
    rows = client.get("/reports/trial-balance", headers=w["h"], params={"as_of": as_of} if as_of else {}).json()
    return next((D(a["balance"]) for a in rows["accounts"] if a["code"] == code), D("0"))


def test_buckets_start_at_the_due_date_and_change_after_30_60_and_90_days(client, shop):
    """Invoiced 2026-08-01 to Mumbai Mart (10 days: due 2026-08-11), 1050.00: not due the day before its due date,
    0_30 on it and 30 days after, 31_60 from 31 days, 61_90 from 61, over_90 from 91. Before its date it is not there."""
    w = shop
    so, _, inv = invoiced(client, w, "mh", "CHIPS", "10")
    on(w, "2026-12-16")
    assert aging(client, w["acct"], as_of="2026-07-31")["customers"] == []
    for day, days, b in [("2026-08-01", -10, "not_due"), ("2026-08-10", -1, "not_due"), ("2026-08-11", 0, "0_30"),
                         ("2026-09-10", 30, "0_30"), ("2026-09-11", 31, "31_60"), ("2026-10-10", 60, "31_60"),
                         ("2026-10-11", 61, "61_90"), ("2026-11-09", 90, "61_90"), ("2026-11-10", 91, "over_90"),
                         ("2026-12-16", 127, "over_90")]:
        got = aging(client, w["acct"], as_of=day)
        [c] = got["customers"]
        [i] = c["invoices"]
        assert (i["days_past_due"], i["bucket"], c[b], got["totals"][b]) == (days, b, "1050.00", "1050.00"), day
        assert [c[x] for x in got["buckets"] if x != b] == ["0.00"] * 4
        assert i == {"invoice_id": inv["id"], "number": inv["number"], "so_id": so["id"], "so_number": so["number"],
                     "invoice_date": "2026-08-01", "due_date": "2026-08-11", "days_past_due": days, "bucket": b,
                     "total": "1050.00", "paid": "0.00", "credited": "0.00", "open": "1050.00"}
        assert (got["account_balance"], got["advances_balance"], got["matches"]) == ("1050.00", "0.00", True)
    assert got["buckets"] == ["not_due", "0_30", "31_60", "61_90", "over_90"]


def test_a_month_of_history_asked_again_gives_what_the_report_said_each_day_and_always_equals_the_accounts(client, shop):
    """September 2026, in date order: two invoices, a part payment, an advance, its allocation and unallocation, a
    credit note on an open invoice, a refund, a bounced receipt, a full payment and a credit note on a paid invoice (its
    money back to the receipt's advance). Every day the report equals 1100 and 2300 as of that day; at the end, each
    day asked again (as_of) is exactly what was recorded that day."""
    w, acct = shop, shop["acct"]
    recorded = {}
    a = b = rc_part = rc_adv = None
    for n in range(30):
        day = date(2026, 9, 1) + timedelta(days=n)
        on(w, day.isoformat())
        if n == 0:
            so_a, s_a, a = invoiced(client, w, "mh", "CHIPS", "10")         # 1050.00, due 11 September
            so_b, s_b, b = invoiced(client, w, "ka", "NUTS", "2")           # 236.00, due today
        elif n == 4:
            rc_part = receipt(client, w, "mh", "500", [{"invoice_id": a["id"], "amount": "500"}])
        elif n == 7:
            rc_adv = receipt(client, w, "mh", "300", [])                     # an advance
        elif n == 11:
            r = client.post(f"/receipts/{rc_adv['id']}/allocations", headers=w["h"],
                            json={"allocations": [{"invoice_id": a["id"], "amount": "300"}]})
            assert r.status_code == 200, r.text
            rc_adv = r.json()
        elif n == 14:
            [alloc] = [x for x in rc_adv["allocations"] if x["kind"] == "allocation"]
            r = client.post(f"/receipts/{rc_adv['id']}/allocations/{alloc['id']}/reverse", headers=acct,
                            json={"reason": "keyed against the wrong invoice"})
            assert r.status_code == 200, r.text
        elif n == 17:
            assert credited(client, w, so_a, s_a, "1")["total"] == "105.00"   # open 550.00 -> 445.00
        elif n == 19:
            r = client.post(f"/receipts/{rc_adv['id']}/refunds", headers=acct,
                            json={"amount": "100", "method": "bank", "reason": "asked for it back"})
            assert r.status_code == 201, r.text
        elif n == 23:
            r = client.post(f"/receipts/{rc_part['id']}/reverse", headers=acct, json={"reason": "bounced"})
            assert r.status_code == 200, r.text
        elif n == 25:
            receipt(client, w, "ka", "236", [{"invoice_id": b["id"], "amount": "236"}])
        elif n == 27:
            assert credited(client, w, so_b, s_b, "1")["total"] == "118.00"   # paid: back to the receipt's advance
        got = aging(client, acct)
        assert got["as_of"] == day.isoformat() and got["matches"] is True, (day, got)
        assert D(got["account_balance"]) == balance(client, w, "1100", day.isoformat())
        assert D(got["advances_balance"]) == -balance(client, w, "2300", day.isoformat())
        recorded[day.isoformat()] = got
    per_day = {d: (r["totals"]["total"], r["totals"]["advances"]) for d, r in recorded.items()}
    assert [per_day[d] for d in ("2026-09-01", "2026-09-05", "2026-09-08", "2026-09-12", "2026-09-15", "2026-09-18",
                                 "2026-09-20", "2026-09-24", "2026-09-26", "2026-09-28")] == [
        ("1286.00", "0.00"), ("786.00", "0.00"), ("786.00", "300.00"), ("486.00", "0.00"), ("786.00", "300.00"),
        ("681.00", "300.00"), ("681.00", "200.00"), ("1181.00", "200.00"), ("945.00", "200.00"), ("945.00", "318.00")]
    sept24 = recorded["2026-09-24"]
    assert [(c["customer"], c["0_30"], c["advances"], c["net"]) for c in sept24["customers"]] == [
        ("Bengaluru Foods", "236.00", "0.00", "236.00"), ("Mumbai Mart", "945.00", "200.00", "745.00")]
    assert sept24["customers"][1]["invoices"][0] | {"invoice_id": 0} == {
        "invoice_id": 0, "number": a["number"], "so_id": so_a["id"], "so_number": so_a["number"],
        "invoice_date": "2026-09-01", "due_date": "2026-09-11", "days_past_due": 13, "bucket": "0_30",
        "total": "1050.00", "paid": "0.00", "credited": "105.00", "open": "945.00"}
    for d, r in recorded.items():
        assert aging(client, acct, as_of=d) == r, d


def test_the_customer_filter_shows_one_customer_and_other_companies_customers_are_not_found(client, shop):
    w = shop
    invoiced(client, w, "mh", "CHIPS", "1")
    invoiced(client, w, "ka", "NUTS", "1")
    got = aging(client, w["acct"], customer_id=w["ka"])
    assert [c["customer"] for c in got["customers"]] == ["Bengaluru Foods"] and got["totals"]["total"] == "118.00"
    assert "matches" not in got and got["customer_id"] == w["ka"]
    other = signup(client, company="Other Co", email="admin@other.com", gstin=gstin("27", "PQRSX6789K"))
    theirs = client.post("/partners", headers=other, json={"kind": "customer", "name": "Theirs", "state_code": "27"}).json()["id"]
    for cid in (theirs, w["vendor"], 999999):
        r = client.get("/reports/ar-aging", headers=w["acct"], params={"customer_id": cid})
        assert (r.status_code, r.json()["error"]) == (404, "Customer not found"), cid
    mine = aging(client, other)
    assert (mine["customers"], mine["totals"]["total"], mine["account_balance"]) == ([], "0.00", "0.00")


def test_as_of_after_today_and_an_unknown_format_are_refused(client, shop):
    w = shop
    r = client.get("/reports/ar-aging", headers=w["acct"], params={"as_of": "2026-08-02"})
    assert (r.status_code, r.json()["error"], r.json()["detail"]) == (422, "as_of cannot be in the future",
                                                                       {"today": "2026-08-01"})
    assert client.get("/reports/ar-aging", headers=w["acct"], params={"format": "xlsx"}).status_code == 422
    assert client.get("/reports/ar-aging", headers=w["acct"], params={"as_of": "2026-13-01"}).status_code == 422


@pytest.mark.parametrize("role, status", [("accountant", 200), ("sales", 403), ("warehouse", 403),
                                          ("purchaser", 403), ("approver", 403)])
def test_only_who_reads_reports_reads_the_aging(client, shop, role, status):
    h = shop["acct"] if role == "accountant" else user(client, shop, f"{role}@acme.com", role)
    assert client.get("/reports/ar-aging", headers=h).status_code == status
    assert client.get("/reports/ar-aging", headers=h, params={"format": "csv"}).status_code == status


def rows_of(r) -> list[dict]:
    text = r.content.decode("utf-8")
    assert text.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(text[1:])))


def test_the_csv_is_the_report_and_a_name_like_a_formula_is_written_as_text(client, shop):
    """Customers named =HYPERLINK(...) and +1-2 (and an invoice of each): their cells start with an apostrophe, so a
    spreadsheet shows them as text and never runs them; money stays plain decimals, days past due plain numbers."""
    w = shop
    evil = '=HYPERLINK("http://example.invalid/x","Click")'
    w["evil"] = client.post("/partners", headers=w["h"], json={"kind": "customer", "name": evil, "state_code": "27",
                                                                "payment_terms_days": 30}).json()["id"]
    w["plus"] = client.post("/partners", headers=w["h"], json={"kind": "customer", "name": "+1-2", "state_code": "27",
                                                                "payment_terms_days": 0}).json()["id"]
    invoiced(client, w, "evil", "CHIPS", "2")
    _, _, inv = invoiced(client, w, "plus", "CHIPS", "1")
    receipt(client, w, "plus", "50", [])
    on(w, "2026-08-20")
    r = client.get("/reports/ar-aging", headers=w["acct"], params={"format": "csv"})
    assert r.status_code == 200 and r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="ar-aging-2026-08-20.csv"'
    rows = rows_of(r)
    assert list(rows[0]) == ["kind", "customer", "invoice", "order", "invoice_date", "due_date", "days_past_due",
                             "bucket", "not_due", "0_30", "31_60", "61_90", "over_90", "open", "advances"]
    assert [(x["kind"], x["customer"], x["bucket"], x["days_past_due"], x["not_due"], x["0_30"], x["open"], x["advances"])
            for x in rows] == [
        ("invoice", "'+1-2", "0_30", "19", "", "105.00", "105.00", ""),
        ("advance", "'+1-2", "", "", "", "", "", "50.00"),
        ("invoice", "'" + evil, "not_due", "-11", "210.00", "", "210.00", ""),
        ("total", "", "", "", "210.00", "105.00", "315.00", "50.00")]
    assert rows[0]["invoice"] == inv["number"] and rows[0]["due_date"] == "2026-08-01"
    report = aging(client, w["acct"])
    assert [c["customer"] for c in report["customers"]] == ["+1-2", evil]       # the JSON keeps the names as they are
    assert rows[-1]["open"] == report["totals"]["total"] and report["matches"] is True


@pytest.mark.parametrize("value, cell", [("=1+1", "'=1+1"), ("+91 98", "'+91 98"), ("-5", "'-5"), ("@SUM(A1)", "'@SUM(A1)"),
                                         ("\tx", "'\tx"), ("\rx", "'\rx"), ("Acme = good", "Acme = good"),
                                         ("INV-26-27-000001", "INV-26-27-000001"), (None, "")])
def test_a_text_cell_starting_like_a_formula_gets_an_apostrophe(value, cell):
    from app.modules.sales.aging import text_cell
    assert text_cell(value) == cell


def test_the_report_runs_the_same_queries_for_three_invoices_or_twelve(client, shop):
    """Grouped queries, never one per invoice or receipt: a company with 10 000 invoices runs the same few scans."""
    from app.core.db import engine
    w = shop
    counts = []
    for batch in (3, 9):
        for _ in range(batch):
            _, _, inv = invoiced(client, w, "mh", "CHIPS", "1")
            receipt(client, w, "mh", "10", [{"invoice_id": inv["id"], "amount": "10"}])
        seen = []
        count = lambda *args, **kw: seen.append(1)
        sa.event.listen(engine, "before_cursor_execute", count)
        try:
            assert aging(client, w["acct"])["matches"] is True
        finally:
            sa.event.remove(engine, "before_cursor_execute", count)
        counts.append(len(seen))
    assert counts[0] == counts[1], counts
