"""Post-deploy smoke test: buy -> make -> sell -> get paid, then integrity checks.
Runs against whatever DATABASE_URL points at (use the restricted runtime role to prove privileges suffice):
    DATABASE_URL=... SECRET_KEY=... ENV=production ALLOW_SIGNUP=false python scripts/smoke_e2e.py
Creates one throwaway company; exits non-zero on any failure."""
import secrets
import sys
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient  # noqa: E402

from app import bootstrap  # noqa: E402
from app.main import app  # noqa: E402

if not __debug__:  # asserts are stripped under -O, which would turn every check into a no-op
    sys.exit("Do not run the smoke test with python -O")
NOTE = "Leaves one throwaway company behind (the ledger is append-only by design): prefer staging."
email, pw = f"smoke-{secrets.token_hex(4)}@example.com", secrets.token_urlsafe(16)
bootstrap.main(f"Smoke {email}", email, pw)
c = TestClient(app)
tok = c.post("/auth/login", data={"username": email, "password": pw}).json()["access_token"]
h = {"Authorization": f"Bearer {tok}"}


def ok(r, code=(200, 201)):
    assert r.status_code in code, f"{r.request.method} {r.request.url.path} -> {r.status_code} {r.text}"
    return r.json()


post = lambda path, body=None: ok(c.post(path, json=body, headers=h))
steel = post("/items", {"sku": "STEEL", "name": "Steel", "kind": "raw"})["id"]
widget = post("/items", {"sku": "WIDGET", "name": "Widget", "kind": "finished"})["id"]
wh = post("/warehouses", {"code": "MAIN", "name": "Main"})["id"]
vendor = post("/partners", {"kind": "vendor", "name": "V"})["id"]
cust = post("/partners", {"kind": "customer", "name": "C"})["id"]
post("/boms", {"item_id": widget, "lines": [{"component_id": steel, "qty": "2"}]})

po = post("/purchase-orders", {"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "100", "unit_price": "10"}]})
post(f"/purchase-orders/{po['id']}/approve")
post(f"/purchase-orders/{po['id']}/receive", {"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "100"}]})
mo = post("/production-orders", {"item_id": widget, "warehouse_id": wh, "qty": "10"})
post(f"/production-orders/{mo['id']}/release")
assert D(post(f"/production-orders/{mo['id']}/complete")["cost"]) == D("200")
so = post("/sales-orders", {"customer_id": cust, "warehouse_id": wh, "lines": [{"item_id": widget, "qty": "4", "unit_price": "100"}]})
for step in ("confirm", "ship", "invoice"):
    post(f"/sales-orders/{so['id']}/{step}")
assert post(f"/sales-orders/{so['id']}/payments", {"amount": "472"})["status"] == "paid"

tb = ok(c.get("/reports/trial-balance", headers=h))
assert D(tb["total_debit"]) == D(tb["total_credit"]), "books do not balance"
assert ok(c.get("/reports/stock-ledger/reconcile", headers=h))["consistent"], "ledger != balances"
inv = next(D(a["balance"]) for a in tb["accounts"] if a["code"] == "1200")
val = sum(D(r["value"]) for r in ok(c.get("/reports/stock", headers=h)))
assert inv == val, "GL inventory != stock valuation"
pnl = ok(c.get("/reports/profit-and-loss", headers=h))
assert D(pnl["income"]) == D("400") and D(pnl["expense"]) == D("80"), pnl
print("SMOKE OK: buy -> make -> sell -> paid; books balance; ledger reconciles; GL == stock value")
