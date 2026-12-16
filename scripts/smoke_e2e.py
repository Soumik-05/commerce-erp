"""Post-deploy smoke test over HTTP: buy -> make -> sell -> get paid, then integrity checks.
    API_URL=https://erp.example.com SMOKE_EMAIL=smoke@example.com SMOKE_PASSWORD=... SMOKE_TOTP_SECRET=... \
        python scripts/smoke_e2e.py
API_URL defaults to http://localhost:8000. SMOKE_EMAIL and SMOKE_PASSWORD are an admin of a company kept for this
test; create it once with `python -m app.bootstrap "Smoke test" smoke@example.com 'a-long-password' <GSTIN>`. Every run adds
its own items, partners, warehouse and documents to that company and they stay (the ledger is append-only by
design): prefer staging. Standard library only, so it runs in the production image. Exits non-zero on any failure.

The smoke admin has two-factor authentication on (it is required for admins): SMOKE_TOTP_SECRET is its base32 TOTP
secret (spaces, line breaks, lowercase and missing "=" padding are fine), from which this script computes the code
(RFC 6238). Enrol the admin with it with
`BOOTSTRAP_TOTP_SECRET=<the same value> python -m app.bootstrap ...` (README: Two-factor authentication). A code works
once, so a run within the same 30 seconds as the previous one waits for the next code."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import sys
import time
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


BASE32 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def _decode(text):
    """A base32 secret as it may be pasted -> (as stored, its bytes): whitespace anywhere (an editor's CR LF), lowercase
    and missing "=" padding are fine. A copy of app/modules/identity/mfa.py _decode, since this script may not import
    the app; tests/core/test_smoke_script.py checks they agree, messages included. ValueError gives lengths only."""
    s = "".join(text.split()).upper().rstrip("=")
    wrong = sum(c not in BASE32 for c in s)
    if wrong:
        raise ValueError(f"it does not decode as base32 ({len(s)} characters without whitespace or padding, {wrong} "
                         "of them not A-Z or 2-7)")
    try:
        return s, base64.b32decode(s + "=" * (-len(s) % 8))
    except ValueError:  # binascii.Error: 8k+1, 8k+3 or 8k+6 characters
        raise ValueError(f"it does not decode as base32 ({len(s)} characters without whitespace or padding: no "
                         "base32 value has that length)") from None


def parse_secret(text):
    """SMOKE_TOTP_SECRET as stored; ValueError unless it decodes to at least 20 bytes (mfa.parse_secret's rules)."""
    s, key = _decode(text)
    if len(key) < 20:
        raise ValueError(f"it decodes to {len(key)} bytes ({len(s)} characters without whitespace or padding)")
    return s


def totp(secret, at, digits=6):
    """The code an authenticator app shows at Unix time `at` for this base32 secret (RFC 6238: SHA-1, 30 seconds)."""
    mac = hmac.new(_decode(secret)[1], struct.pack(">Q", int(at // 30)), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def request(method, path, body=None, *, form=None, token=None):
    """(status, JSON answer) of one request with a JSON body (or a form, for login)."""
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
    return status, text


def call(method, path, body=None, *, form=None, token=None):
    """One request; any answer but 200 or 201 is a failure."""
    status, text = request(method, path, body, form=form, token=token)
    check(status in (200, 201), f"{method} {path} -> {status} {text[:500]}")
    return json.loads(text)


def sign_in(email, password):
    """The access token: the password, then a code computed from SMOKE_TOTP_SECRET when the login asks for one."""
    answer = call("POST", "/auth/login", form={"username": email, "password": password})
    if "access_token" in answer:
        return answer["access_token"]
    check(answer.get("mfa") == "code", f"the smoke admin has no two-factor authentication yet (the login answered "
          f"mfa={answer.get('mfa')!r}): create it with BOOTSTRAP_TOTP_SECRET set (README)")
    given = os.getenv("SMOKE_TOTP_SECRET") or ""
    check(given, "the login asks for a two-factor code: set SMOKE_TOTP_SECRET (README)")
    try:
        secret = parse_secret(given)
    except ValueError as e:  # its lengths only, never the value
        raise SmokeFailure(f"SMOKE_TOTP_SECRET must be a base32 secret of at least 20 bytes, but {e}. See the README, "
                           "\"Two-factor authentication\".") from None
    body = {"mfa_token": answer["mfa_token"], "code": totp(secret, time.time())}
    status, text = request("POST", "/auth/login/code", body)
    if status == 401:  # the previous run, within these 30 seconds, used this code: wait for the next one
        time.sleep(30 - time.time() % 30 + 1)
        body["code"] = totp(secret, time.time())
        status, text = request("POST", "/auth/login/code", body)
    check(status == 200, f"POST /auth/login/code -> {status} {text[:500]}")
    return json.loads(text)["access_token"]


def main():
    email, password = os.getenv("SMOKE_EMAIL"), os.getenv("SMOKE_PASSWORD")
    if not email or not password:
        sys.exit(__doc__)
    token = sign_in(email, password)

    def get(path):
        return call("GET", path, token=token)

    def post(path, body=None):
        return call("POST", path, body, token=token)

    run = secrets.token_hex(4).upper()  # new codes every run, so the test can run again in the same company
    pnl_before = get("/reports/profit-and-loss")
    steel = post("/items", {"sku": f"SMOKE-STEEL-{run}", "name": "Steel", "kind": "raw", "gst_rate": "18"})["id"]
    widget = post("/items", {"sku": f"SMOKE-WIDGET-{run}", "name": "Widget", "kind": "finished", "gst_rate": "18"})["id"]
    state = get("/company/settings")["gst_state_code"]     # partners in the company's own state (roadmap 1.4)
    wh = post("/warehouses", {"code": f"SMOKE-{run}", "name": "Smoke test"})["id"]
    vendor = post("/partners", {"kind": "vendor", "name": f"Smoke vendor {run}", "state_code": state})["id"]
    cust = post("/partners", {"kind": "customer", "name": f"Smoke customer {run}", "state_code": state})["id"]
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
