"""GET /reports/receivables (roadmap 0.2.8): invoiced sales orders not fully paid, each with its invoice date, due date
(the invoice date plus the customer's payment terms) and days overdue as of the company's today; the total equals the
receivables account (1100)."""
from decimal import Decimal

from tests.conftest import make_widgets, signup, stock_up, user


def order(client, w, customer, qty="1", *steps):
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": customer, "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["widget"], "qty": qty, "unit_price": "500"}]}).json()
    for step in steps:
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200, step
    return so


def receivables(client, h):
    r = client.get("/reports/receivables", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def ar_balance(client, h) -> Decimal:
    return next(Decimal(a["balance"]) for a in client.get("/reports/trial-balance", headers=h).json()["accounts"]
                if a["code"] == "1100")


def test_receivables_list_open_invoices_with_due_dates_and_equal_the_account(client, world, books_at):
    w = world
    acct = user(client, w, "acct@acme.com", "accountant")
    quick = client.post("/partners", headers=w["h"], json={"kind": "customer", "name": "QuickPay",
                                                           "payment_terms_days": 15, "state_code": "27"}).json()["id"]
    books_at("2026-11-01T06:30:00+00:00")
    stock_up(client, w)
    make_widgets(client, w, "10")
    first = order(client, w, w["cust"], "2", "confirm", "ship", "invoice")          # 1180.00, due 1 December
    assert client.post(f"/sales-orders/{first['id']}/payments", headers=acct, json={"amount": "200"}).status_code == 200
    paid = order(client, w, w["cust"], "1", "confirm", "ship", "invoice")           # 590.00, paid in full
    assert client.post(f"/sales-orders/{paid['id']}/payments", headers=w["h"], json={"amount": "590"}).status_code == 200
    books_at("2026-12-10T06:30:00+00:00")
    second = order(client, w, quick, "1", "confirm", "ship", "invoice")             # 590.00, due 25 December
    order(client, w, quick, "1", "confirm", "ship")                                 # shipped, not invoiced
    books_at("2026-12-13T06:30:00+00:00")
    line = lambda so, customer, name, invoiced, due, late, total, paid_, open_: {
        "so_id": so["id"], "so_number": so["number"], "customer_id": customer, "customer": name,
        "invoice_date": invoiced, "due_date": due, "days_overdue": late, "total": total, "credited": "0.00",        # credit notes (roadmap 1.7)
        "paid": paid_, "open": open_}
    report = receivables(client, acct)
    assert report["lines"] == [line(first, w["cust"], "BuyerCo", "2026-11-01", "2026-12-01", 12, "1180.00", "200.00", "980.00"),
                               line(second, quick, "QuickPay", "2026-12-10", "2026-12-25", 0, "590.00", "0.00", "590.00")]
    assert report["total"] == report["account_balance"] == "1570.00"
    assert ar_balance(client, w["h"]) == Decimal("1570.00")
    [payment] = client.get(f"/sales-orders/{paid['id']}/payments", headers=w["h"]).json()
    assert client.post(f"/sales-orders/{paid['id']}/payments/{payment['id']}/reverse", headers=acct,
                       json={"reason": "bounced"}).status_code == 200                # owed again
    report = receivables(client, acct)
    assert [l["so_id"] for l in report["lines"]] == [first["id"], paid["id"], second["id"]]
    assert report["total"] == report["account_balance"] == "2160.00" and ar_balance(client, w["h"]) == Decimal("2160.00")


def test_receivables_are_for_finance_of_their_own_company(client, world):
    w = world
    for role in ("purchaser", "approver", "warehouse", "sales"):
        assert client.get("/reports/receivables", headers=user(client, w, f"{role}@acme.com", role)).status_code == 403
    assert receivables(client, w["h"]) == {"lines": [], "total": "0.00", "account_balance": "0.00", "advances": "0.00",
                                           "net": "0.00"}                  # advances: 2300 (roadmap 1.6)
    assert receivables(client, signup(client, "Other Co", "boss@other.com"))["lines"] == []
