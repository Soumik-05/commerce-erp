"""Zero-value postings (R10): goods received at price 0, made from them, shipped at no cost, invoiced at 0, billed at 0,
and a zero receipt reversed. Each posts a journal entry with no lines, as every posting does: the record that the
document was posted and when (a later posting of it may not be dated before; a receipt points at its entry; a reversal
reverses it), never an amount. Decided 2026-12-15 (roadmap 0.2.10): they stay, and change no balance or report."""
from datetime import date, timedelta
from decimal import Decimal

from tests.conftest import make_widgets, stock_up

MONEY_REPORTS = ("/reports/trial-balance", "/reports/profit-and-loss", "/reports/grni", "/reports/payables",
                 "/reports/receivables", "/reports/stock-ledger/reconcile", "/reports/shortages")


def reports(client, h) -> dict:
    return {path: client.get(path, headers=h).json() for path in MONEY_REPORTS}


def stock(client, h) -> dict:
    return {r["sku"]: (r["qty"], r["value"]) for r in client.get("/reports/stock", headers=h).json()}


def journals(client, h) -> list:
    return client.get("/reports/journals", headers=h, params={"limit": 200}).json()


def test_zero_value_postings_leave_entries_without_lines_and_change_no_balance_or_report(client, world):
    w, h = world, world["h"]
    stock_up(client, w)                                                       # real values first, at the main warehouse
    make_widgets(client, w, "5")
    before, stock_before, seen = reports(client, h), stock(client, h), {e["id"] for e in journals(client, h)}
    free = client.post("/warehouses", headers=h, json={"code": "FREE", "name": "Free goods"}).json()["id"]

    def received(lines):
        po = client.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": lines}).json()
        assert client.post(f"/purchase-orders/{po['id']}/approve", headers=h).status_code == 200
        r = client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={
            "warehouse_id": free, "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]})
        assert r.status_code == 200, r.text
        return po
    gift = received([{"item_id": w["steel"], "qty": "4", "unit_price": "0"},
                     {"item_id": w["bolt"], "qty": "8", "unit_price": "0"}])
    mo = client.post("/production-orders", headers=h, json={"item_id": w["widget"], "warehouse_id": free,
                                                             "qty": "2"}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=h).status_code == 200
    assert client.post(f"/production-orders/{mo['id']}/complete", headers=h).status_code == 200   # made at no cost
    so = client.post("/sales-orders", headers=h, json={"customer_id": w["cust"], "warehouse_id": free,
                     "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "0"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=h).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=h).status_code == 200            # at no cost
    today = date.fromisoformat(client.get("/periods", headers=h).json()["today"])
    early = client.post(f"/sales-orders/{so['id']}/invoice", headers=h,
                        json={"posting_date": (today - timedelta(days=1)).isoformat()})
    assert early.status_code == 409 and early.json()["error"] == "This document already has a later posting"
    assert client.post(f"/sales-orders/{so['id']}/invoice", headers=h).status_code == 200          # at 0
    lines = client.get(f"/purchase-orders/{gift['id']}", headers=h).json()["lines"]
    bill = client.post(f"/purchase-orders/{gift['id']}/bills", headers=h, json={
        "vendor_ref": "FREE-1", "bill_date": today.isoformat(),
        "lines": [{"line_id": l["id"], "qty": l["qty"], "unit_price": "0"} for l in lines]})
    assert bill.status_code == 201 and bill.json()["status"] == "posted", bill.text                 # billed at 0
    spare = received([{"item_id": w["steel"], "qty": "1", "unit_price": "0"}])
    receipt = client.get(f"/purchase-orders/{spare['id']}/receipts", headers=h).json()[0]
    r = client.post(f"/purchase-orders/{spare['id']}/receipts/{receipt['id']}/reverse", headers=h,
                    json={"reason": "Sent back"})
    assert r.status_code == 200, r.text

    new = sorted((e for e in journals(client, h) if e["id"] not in seen), key=lambda e: e["id"])
    assert [(e["ref_type"], e["ref_id"]) for e in new] == [
        ("PO_RECEIPT", gift["id"]), ("SO_SHIP", so["id"]), ("INVOICE", so["id"]), ("SUPPLIER_BILL", gift["id"]),
        ("PO_RECEIPT", spare["id"]), ("PO_RECEIPT", spare["id"])]                # production posts no entry
    assert all(e["lines"] == [] for e in new)
    assert new[-1]["reverses_id"] == new[-2]["id"] and new[-2]["reversed_by_id"] == new[-1]["id"]
    assert reports(client, h) == before                                      # every balance and report as it was
    after = stock(client, h)                                                  # one more widget, worth nothing
    assert {sku: v for sku, (_, v) in after.items()} == {sku: v for sku, (_, v) in stock_before.items()}
    assert {sku: q for sku, (q, _) in after.items() if sku != "WIDGET"} == {
        sku: q for sku, (q, _) in stock_before.items() if sku != "WIDGET"}
    assert Decimal(after["WIDGET"][0]) == Decimal(stock_before["WIDGET"][0]) + 1
    gl = next(a["balance"] for a in before["/reports/trial-balance"]["accounts"] if a["code"] == "1200")
    assert Decimal(str(gl)) == sum(Decimal(v) for _, v in after.values())     # GL inventory equals the stock valuation
