"""Sales order cancel (roadmap 1.2, with 1.1's "cancel restores availability"): a draft or confirmed order is cancelled
with a reason, kept in the audit log; a confirmed order's stock reservation is released. A shipped order is not
cancelled (returns, 1.7), nor one already cancelled; a cancelled order takes no further step. Idempotent. A partially
shipped order's unshipped rest is cancelled (1.5): tests/sales/test_invoices.py."""
from decimal import Decimal

import pytest

from tests.conftest import make_widgets, posting_counts, signup, stock_up, user

REASON = {"reason": "customer withdrew the order"}
STEPS = {"confirmed": ["confirm"], "partially_shipped": ["confirm"], "shipped": ["confirm", "ship"],
         "invoiced": ["confirm", "ship", "invoice"]}


@pytest.fixture
def shop(client, world):
    stock_up(client, world)
    assert make_widgets(client, world)[1].status_code == 200          # 10 widgets
    return world


def order(client, w, qty="4"):
    r = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                    "lines": [{"item_id": w["widget"], "qty": qty, "unit_price": "500"}]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def at(client, w, status, qty="4") -> int:
    """An order in status (draft, confirmed, partially_shipped, shipped, invoiced, paid or cancelled)."""
    so = order(client, w, qty)
    for step in STEPS.get(status, ["confirm", "ship", "invoice"] if status == "paid" else []):
        assert client.post(f"/sales-orders/{so}/{step}", headers=w["h"]).status_code == 200
    if status == "partially_shipped":                     # one unit of it shipped (roadmap 1.3)
        line = client.get(f"/sales-orders/{so}", headers=w["h"]).json()["lines"][0]["id"]
        assert client.post(f"/sales-orders/{so}/shipments", headers=w["h"],
                           json={"lines": [{"line_id": line, "qty": "1"}]}).status_code == 201
    if status == "paid":
        due = client.get(f"/sales-orders/{so}", headers=w["h"]).json()["due"]
        assert client.post(f"/sales-orders/{so}/payments", headers=w["h"], json={"amount": due}).status_code == 200
    if status == "cancelled":
        assert cancel(client, w, so).status_code == 200
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == status
    return so


def cancel(client, w, so, body=None, h=None, key=None):
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/sales-orders/{so}/cancel", headers=headers, json=REASON if body is None else body)


def widgets(client, w) -> tuple[Decimal, Decimal, Decimal]:
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == "WIDGET")
    return Decimal(row["qty"]), Decimal(row["reserved"]), Decimal(row["available"])


def cancels(client, w) -> list[dict]:
    return [a for a in client.get("/reports/audit", headers=w["h"], params={"limit": 500}).json()
            if a["entity"] == "sales_order" and a["action"] == "cancel"]


@pytest.mark.parametrize("status", ["draft", "confirmed"])
def test_a_draft_or_confirmed_order_is_cancelled_with_its_reason_in_the_audit_log(client, shop, status):
    w = shop
    so = at(client, w, status)
    counts = posting_counts()
    r = cancel(client, w, so)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == "cancelled"
    assert [(a["entity_id"], a["detail"]) for a in cancels(client, w)] == [
        (so, {"reason": REASON["reason"], "scope": "whole order"})]
    assert posting_counts() == counts                                # no journal entry, no stock movement
    assert widgets(client, w) == (10, 0, 10)
    assert [s["status"] for s in client.get("/sales-orders", headers=w["h"], params={"status": "cancelled"}).json()] == [
        "cancelled"]


@pytest.mark.parametrize("status", ["shipped", "invoiced", "paid", "cancelled"])
def test_shipped_invoiced_paid_and_cancelled_orders_are_not_cancelled(client, shop, status):
    """A partially shipped order is: its unshipped rest (roadmap 1.5, tests/sales/test_invoices.py)."""
    w = shop
    so = at(client, w, status)
    counts, before, audits = posting_counts(), widgets(client, w), len(cancels(client, w))
    r = cancel(client, w, so)
    assert r.status_code == 409 and r.json() == {"error": f"Cannot cancel an order in status {status}", "detail": None}
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == status
    assert (posting_counts(), widgets(client, w), len(cancels(client, w))) == (counts, before, audits)


@pytest.mark.parametrize("step, body, error", [
    ("confirm", None, "Order is cancelled, expected draft"),
    ("ship", None, "Order is cancelled, expected confirmed"),
    ("invoice", None, "Order is cancelled, expected shipped"),
    ("payments", {"amount": "10"}, "Only invoiced orders can be paid"),
    ("shipment/reverse", {"reason": "posted by mistake"}, "Order is cancelled, expected shipped"),
    ("shipments", "its line", "Order is cancelled, expected confirmed"),
])
def test_a_cancelled_order_takes_no_further_step(client, shop, step, body, error):
    w = shop
    so = at(client, w, "cancelled")
    if body == "its line":                                # a shipment of the order's own line (roadmap 1.3)
        line = client.get(f"/sales-orders/{so}", headers=w["h"]).json()["lines"][0]["id"]
        body = {"lines": [{"line_id": line, "qty": "1"}]}
    r = client.post(f"/sales-orders/{so}/{step}", headers=w["h"], json=body)
    assert r.status_code == 409 and r.json()["error"] == error


def test_cancel_releases_the_reservation_so_the_stock_is_available_again(client, shop):
    """Roadmap 1.1 acceptance: cancel restores availability."""
    w = shop
    held = at(client, w, "confirmed", "10")
    assert widgets(client, w) == (10, 10, 0)
    waiting = order(client, w, "3")
    assert client.post(f"/sales-orders/{waiting}/confirm", headers=w["h"]).status_code == 409
    assert cancel(client, w, held).status_code == 200
    assert widgets(client, w) == (10, 0, 10)
    assert client.post(f"/sales-orders/{waiting}/confirm", headers=w["h"]).status_code == 200
    assert widgets(client, w) == (10, 3, 7)
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_cancel_is_idempotent_and_needs_a_reason(client, shop):
    w = shop
    so = at(client, w, "confirmed")
    first = cancel(client, w, so, key="cancel-1")
    again = cancel(client, w, so, key="cancel-1")
    assert first.status_code == again.status_code == 200 and again.json() == first.json()
    assert len(cancels(client, w)) == 1 and widgets(client, w) == (10, 0, 10)       # released once
    r = cancel(client, w, so, body={"reason": "another reason"}, key="cancel-1")
    assert r.status_code == 422 and r.json()["error"] == "Idempotency-Key was already used for a different request"
    other = at(client, w, "draft")
    for body in ({}, {"reason": "no"}, {"reason": "x" * 501}):
        assert cancel(client, w, other, body=body).status_code == 422
    assert client.get(f"/sales-orders/{other}", headers=w["h"]).json()["status"] == "draft"


def test_only_sales_cancels_and_only_its_own_companys_orders(client, shop):
    w = shop
    so = at(client, w, "confirmed")
    acct = user(client, w, "acct@acme.com", "accountant")             # sales.read, not sales.write
    assert cancel(client, w, so, h=acct).status_code == 403
    clerk = user(client, w, "sales@acme.com", "sales")
    stranger = signup(client, "Other Co", "other@other.com")
    assert cancel(client, w, so, h=stranger).status_code == 404
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == "confirmed"
    assert cancel(client, w, so, h=clerk).status_code == 200
