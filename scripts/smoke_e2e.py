"""Post-deploy smoke test over HTTP: buy -> make -> sell -> get paid, then integrity checks.
    API_URL=https://erp.example.com SMOKE_EMAIL=smoke@example.com SMOKE_PASSWORD=... python scripts/smoke_e2e.py
API_URL defaults to http://localhost:8000. SMOKE_EMAIL and SMOKE_PASSWORD are an admin of a company kept for this
test; create it once with `python -m app.bootstrap "Smoke test" smoke@example.com 'a-long-password'`. Every run adds
its own items, partners, warehouse and documents to that company and they stay (the ledger is append-only by
design): prefer staging. Standard library only, so it runs in the production image. Exits non-zero on any failure."""
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal as D

API = os.getenv("API_URL", "http://localhost:8000").rstrip("/")


class SmokeFailure(Exception):
    pass


def check(ok, message):
    """Not assert: python -O would strip every check."""
    if not ok:
        raise SmokeFailure(message)


def call(method, path, body=None, *, form=None, token=None):
    """One request with a JSON body (or a form, for login); any answer but 200 or 201 is a failure."""
    headers, data = {"Accept": "application/json"}, None
    if form is not None:
        headers["Content-Type"], data = "application/x-www-form-urlencoded", urllib.parse.urlencode(form).encode()
    elif body is not None:
        headers["Content-Type"], data = "application/json", json.dumps(body).encode()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(API + path, data, headers, method=method), timeout=30) as r:
            status, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:  # 4xx and 5xx arrive as exceptions; report them like any wrong answer
        status, text = e.code, e.read().decode()
    check(status in (200, 201), f"{method} {path} -> {status} {text[:500]}")
    return json.loads(text)


def main():
    email, password = os.getenv("SMOKE_EMAIL"), os.getenv("SMOKE_PASSWORD")
    if not email or not password:
        sys.exit(__doc__)
    token = call("POST", "/auth/login", form={"username": email, "password": password})["access_token"]

    def get(path):
        return call("GET", path, token=token)

    def post(path, body=None):
        return call("POST", path, body, token=token)

    run = secrets.token_hex(4).upper()  # new codes every run, so the test can run again in the same company
    pnl_before = get("/reports/profit-and-loss")
    steel = post("/items", {"sku": f"SMOKE-STEEL-{run}", "name": "Steel", "kind": "raw"})["id"]
    widget = post("/items", {"sku": f"SMOKE-WIDGET-{run}", "name": "Widget", "kind": "finished"})["id"]
    wh = post("/warehouses", {"code": f"SMOKE-{run}", "name": "Smoke test"})["id"]
    vendor = post("/partners", {"kind": "vendor", "name": f"Smoke vendor {run}"})["id"]
    cust = post("/partners", {"kind": "customer", "name": f"Smoke customer {run}"})["id"]
    post("/boms", {"item_id": widget, "lines": [{"component_id": steel, "qty": "2"}]})

    po = post("/purchase-orders", {"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "100", "unit_price": "10"}]})
    post(f"/purchase-orders/{po['id']}/approve")
    post(f"/purchase-orders/{po['id']}/receive", {"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "100"}]})
    mo = post("/production-orders", {"item_id": widget, "warehouse_id": wh, "qty": "10"})
    post(f"/production-orders/{mo['id']}/release")
    cost = D(post(f"/production-orders/{mo['id']}/complete")["cost"])
    check(cost == D("200"), f"production order cost {cost}, expected 200")
    so = post("/sales-orders", {"customer_id": cust, "warehouse_id": wh, "lines": [{"item_id": widget, "qty": "4", "unit_price": "100"}]})
    for step in ("confirm", "ship", "invoice"):
        post(f"/sales-orders/{so['id']}/{step}")
    status = post(f"/sales-orders/{so['id']}/payments", {"amount": "472"})["status"]
    check(status == "paid", f"sales order is {status!r} after a payment of 472, expected 'paid'")

    tb = get("/reports/trial-balance")
    check(D(tb["total_debit"]) == D(tb["total_credit"]), f"books do not balance: {tb['total_debit']} != {tb['total_credit']}")
    check(get("/reports/stock-ledger/reconcile")["consistent"], "stock balances do not reconcile with the ledger")
    inv = next((D(a["balance"]) for a in tb["accounts"] if a["code"] == "1200"), None)
    val = sum((D(r["value"]) for r in get("/reports/stock")), D(0))
    check(inv == val, f"GL inventory (1200) {inv} != stock valuation {val}")
    pnl = get("/reports/profit-and-loss")
    income, expense = D(pnl["income"]) - D(pnl_before["income"]), D(pnl["expense"]) - D(pnl_before["expense"])
    check(income == D("400") and expense == D("80"), f"this run added income {income} and expense {expense}, expected 400 and 80")
    print("SMOKE OK: buy -> make -> sell -> paid; books balance; ledger reconciles; GL == stock value")


if __name__ == "__main__":
    try:
        main()
    except SmokeFailure as e:
        sys.exit(f"SMOKE FAILED: {e}")
    except urllib.error.URLError as e:
        sys.exit(f"SMOKE FAILED: cannot reach {API}: {e.reason}")
