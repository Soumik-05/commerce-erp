"""Regression tests for every red-team finding."""
import dataclasses
import os
import subprocess
import sys
import time
from decimal import Decimal

import pytest

from .conftest import login, signup, stock_up

D = Decimal
ROOT = os.path.dirname(os.path.dirname(__file__))


def run_py(code, **env):
    e = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "ENV", "DATABASE_URL")}
    e.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=e, capture_output=True, text=True)


def stock(client, h):
    return {r["sku"]: D(r["qty"]) for r in client.get("/reports/stock", headers=h).json()}


# ---- findings 1-3: cross-tenant / invalid references
def test_cannot_reference_other_tenants_item_or_warehouse(client, world):
    a = world
    hb = signup(client, "B Co", "b@b.com")
    b_item = client.post("/items", json={"sku": "BSTEEL", "name": "x", "kind": "raw"}, headers=hb).json()["id"]
    b_wh = client.post("/warehouses", json={"code": "B", "name": "b"}, headers=hb).json()["id"]
    line = lambda item: {"vendor_id": a["vendor"], "lines": [{"item_id": item, "qty": "999", "unit_price": "1"}]}
    assert client.post("/purchase-orders", headers=a["h"], json=line(b_item)).status_code == 404
    assert client.post("/purchase-orders", headers=a["h"], json=line(987654)).status_code == 404
    po = client.post("/purchase-orders", headers=a["h"], json=line(a["steel"])).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=a["h"])
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=a["h"], json={
        "warehouse_id": b_wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "1"}]})
    assert r.status_code == 404
    assert stock(client, hb)["BSTEEL"] == 0
    so = {"customer_id": a["cust"], "warehouse_id": a["wh"], "lines": [{"item_id": b_item, "qty": "1", "unit_price": "5"}]}
    assert client.post("/sales-orders", headers=a["h"], json=so).status_code == 404


# ---- finding 8: guessable secret
@pytest.mark.parametrize("env", [{}, {"SECRET_KEY": "change-me-in-production"}, {"SECRET_KEY": "short"}])
def test_app_refuses_weak_secret(env):
    r = run_py("import app.core.config", **env)
    assert r.returncode != 0 and "SECRET_KEY" in r.stderr


def test_forged_token_with_old_default_secret_is_rejected(client, world):
    import jwt
    forged = jwt.encode({"sub": "1", "tid": 1, "role": "admin", "exp": int(time.time()) + 600},
                        "change-me-in-production", algorithm="HS256")
    assert client.get("/reports/audit", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# ---- findings 9, 10, 16: brute force, enumeration, signup abuse
def test_login_lockout_after_repeated_failures(client, world):
    for _ in range(5):
        assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 401
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 429
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"}).status_code == 429


def test_unknown_and_known_emails_take_similar_time(client, world):
    def t(email):
        s = time.perf_counter()
        client.post("/auth/login", data={"username": email, "password": "wrongwrong1"})
        return time.perf_counter() - s
    known, unknown = t("admin@acme.com"), t("ghost@nowhere.com")
    assert 0.3 < known / unknown < 3.0


def test_signup_is_rate_limited_and_can_be_disabled(client, monkeypatch):
    codes = [client.post("/auth/register-tenant", json={"company": f"Co{i}", "email": f"u{i}@x.com", "password": "supersecret1"}).status_code for i in range(7)]
    assert codes[:5] == [201] * 5 and codes[5:] == [429, 429]
    from app.core.ratelimit import limiter
    from app.modules.identity import router as auth
    limiter.reset()
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, allow_signup=False))
    assert client.post("/auth/register-tenant", json={"company": "Zed", "email": "z@x.com", "password": "supersecret1"}).status_code == 403


# ---- findings 6, 7: password length, email case
def test_long_password_rejected_cleanly_and_emails_are_case_insensitive(client, world):
    r = client.post("/auth/register-tenant", json={"company": "Long", "email": "l@l.com", "password": "x" * 100})
    assert r.status_code == 422
    r = client.post("/auth/register-tenant", json={"company": "Dup", "email": "ADMIN@Acme.com", "password": "supersecret1"})
    assert r.status_code == 409
    assert client.post("/auth/login", data={"username": "ADMIN@ACME.COM", "password": "supersecret1"}).status_code == 200


def test_deactivated_user_loses_access_immediately(client, world):
    w = world
    uid = client.post("/users", headers=w["h"], json={"email": "t@acme.com", "password": "supersecret1", "role": "sales"}).json()["id"]
    h = login(client, "t@acme.com")
    assert client.get("/items", headers=h).status_code == 200
    assert client.post(f"/users/{uid}/deactivate", headers=w["h"]).status_code == 200
    assert client.get("/items", headers=h).status_code == 401


# ---- finding 5: idempotency bound to the request
def test_idempotency_key_rejects_different_body_or_user(client, world):
    w = world
    mk = lambda qty: {"vendor_id": w["vendor"], "lines": [{"item_id": w["steel"], "qty": qty, "unit_price": "1"}]}
    h = {**w["h"], "Idempotency-Key": "k1"}
    r1 = client.post("/purchase-orders", headers=h, json=mk("1"))
    assert client.post("/purchase-orders", headers=h, json=mk("1")).json() == r1.json()     # true retry
    assert client.post("/purchase-orders", headers=h, json=mk("999")).status_code == 422    # different body
    client.post("/users", headers=w["h"], json={"email": "b@acme.com", "password": "supersecret1", "role": "purchaser"})
    other = {**login(client, "b@acme.com"), "Idempotency-Key": "k1"}
    assert client.post("/purchase-orders", headers=other, json=mk("1")).status_code == 422  # different user


# ---- finding 11: split POs
def test_splitting_pos_does_not_bypass_approval_limit(client, world):
    w = world
    for e in ("p1@acme.com", "p2@acme.com"):
        client.post("/users", headers=w["h"], json={"email": e, "password": "supersecret1", "role": "purchaser"})
    p1, p2 = login(client, "p1@acme.com"), login(client, "p2@acme.com")
    ids = [client.post("/purchase-orders", headers=p1, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "9000", "unit_price": "10"}]}).json()["id"] for _ in range(3)]
    codes = [client.post(f"/purchase-orders/{i}/approve", headers=p2).status_code for i in ids]
    assert codes == [200, 403, 403]
    assert client.post(f"/purchase-orders/{ids[1]}/approve", headers=w["h"]).status_code == 200   # admin can


# ---- finding 12: books agree with the stock ledger
def test_gl_inventory_always_equals_stock_valuation(client, world):
    w = world
    for _ in range(3):
        stock_up(client, w, steel_qty="0.3333", steel_price="1.37", bolt_qty="7.1111", bolt_price="0.43")
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "0.3"}).json()
    client.post(f"/production-orders/{mo['id']}/release", headers=w["h"])
    assert client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"]).status_code == 200
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
         "lines": [{"item_id": w["widget"], "qty": "0.1", "unit_price": "100"}]}).json()
    for step in ("confirm", "ship"):
        assert client.post(f"/sales-orders/{so['id']}/{step}", headers=w["h"]).status_code == 200
    gl = next(D(a["balance"]) for a in client.get("/reports/trial-balance", headers=w["h"]).json()["accounts"] if a["code"] == "1200")
    sub = sum(D(r["value"]) for r in client.get("/reports/stock", headers=w["h"]).json())
    assert gl == sub


# ---- findings 13-15: limits, docs, price control, headers
def test_line_limit_and_price_control_and_headers(client, world):
    w = world
    big = {"vendor_id": w["vendor"], "lines": [{"item_id": w["steel"], "qty": "1", "unit_price": "1"}] * 201}
    assert client.post("/purchase-orders", headers=w["h"], json=big).status_code == 422
    client.post("/users", headers=w["h"], json={"email": "s@acme.com", "password": "supersecret1", "role": "sales"})
    s = login(client, "s@acme.com")
    zero = {"customer_id": w["cust"], "warehouse_id": w["wh"], "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "0"}]}
    assert client.post("/sales-orders", headers=s, json=zero).status_code == 422
    assert client.post("/sales-orders", headers=w["h"], json=zero).status_code == 201        # admin may
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"


def test_docs_hidden_in_production():
    code = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
            "c = TestClient(app)\nprint(c.get('/docs').status_code, c.get('/openapi.json').status_code)")
    r = run_py(code, ENV="production", SECRET_KEY="x" * 40, DATABASE_URL="sqlite:///:memory:")
    assert r.stdout.split()[-2:] == ["404", "404"], r.stderr[-300:]
