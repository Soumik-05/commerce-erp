"""Fingerprints of the API and schema, to prove a refactor changed nothing.

    python scripts/api_fingerprint.py routes      every operation as METHOD PATH (sorted) + the OpenAPI sha256
    python scripts/api_fingerprint.py api         METHOD PATH, required permission, Idempotency-Key, operation id, tags
    python scripts/api_fingerprint.py ddl         CREATE TABLE / CREATE INDEX for every table (PostgreSQL dialect)
    DATABASE_URL=<empty db> python scripts/api_fingerprint.py transcript
        replays a fixed scenario (~110 calls) on an EMPTY database and prints status + body of each call, with
        tokens and timestamps masked. For PostgreSQL, point DATABASE_URL at a fresh `alembic upgrade head` database.
    DATABASE_URL=<empty db> python scripts/api_fingerprint.py sqltrace
        the SQL the transcript runs, in order (statements inside one flush sorted), parameters masked the same way

Output goes to stdout. Compare a saved copy with `git diff --no-index`."""
import hashlib
import inspect
import io
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ["ENV"] = "dev"
os.environ["ALLOW_SIGNUP"] = "true"  # the transcript signs companies up; it is off unless set
os.environ["SECRET_KEY"] = "fingerprint-secret-key-0123456789abcdef"
os.environ["MFA_ENCRYPTION_KEY"] = "f1" * 32

from fastapi.routing import APIRoute  # noqa: E402

import app.main as main  # noqa: E402  (imports every router and model)


def _api_routes(routes):
    for r in routes:
        if isinstance(r, APIRoute):
            yield r
        inner = getattr(r, "original_router", None)  # FastAPI 0.165 wraps included routers
        if inner is not None:
            yield from _api_routes(inner.routes)


def _dependencies(dependant):
    for d in dependant.dependencies:
        yield d
        yield from _dependencies(d)


def _permission(route) -> str:
    for d in _dependencies(route.dependant):
        if getattr(d.call, "__qualname__", "") == "require.<locals>.dep":
            return inspect.getclosurevars(d.call).nonlocals["perm"]
    if any(getattr(d.call, "__name__", "") == "current" for d in _dependencies(route.dependant)):
        return "(logged in)"
    return "(public)"


def routes() -> str:
    spec = main.app.openapi()
    lines = sorted(f"{m.upper()} {p}" for p, ops in spec["paths"].items() for m in ops)
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return "\n".join(lines + [f"openapi-sha256 {digest}"]) + "\n"


def api() -> str:
    spec = main.app.openapi()
    rows = []
    for r in _api_routes(main.app.routes):
        if not r.include_in_schema:
            continue
        idem = any(p.field_info.alias == "Idempotency-Key" for p in r.dependant.header_params)
        for m in sorted(r.methods):
            op = spec["paths"][r.path][m.lower()]
            rows.append(f"{m} {r.path} | perm={_permission(r)} | idempotency-key={'yes' if idem else 'no'} | "
                        f"op={op['operationId']} | tags={','.join(op.get('tags', []))} | status={r.status_code}")
    return "\n".join(sorted(rows)) + "\n"


def ddl() -> str:
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable
    meta = main.Base.metadata
    out = []
    for name in sorted(meta.tables):
        t = meta.tables[name]
        out.append(str(CreateTable(t).compile(dialect=postgresql.dialect())).strip() + ";")
        for ix in sorted(t.indexes, key=lambda i: i.name or ""):
            out.append(str(CreateIndex(ix).compile(dialect=postgresql.dialect())).strip() + ";")
    return "\n\n".join(out) + "\n"


# ------------------------------------------------------------------ golden transcript
def _mask(obj, key=""):
    if isinstance(obj, dict):
        return {k: _mask(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask(v, key) for v in obj]
    if key in ("access_token", "mfa_token", "secret", "otpauth_uri", "backup_codes"):   # random every run
        return "<token>"
    if (key == "at" or key.endswith("_at")) and obj is not None:
        return "<time>"
    return obj


def _workbook(sheets: dict) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def transcript(sql_log: list | None = None) -> str:
    from fastapi.testclient import TestClient
    log = []
    c = TestClient(main.app, raise_server_exceptions=False)
    c.__enter__()  # runs the lifespan (create_all on SQLite; a no-op on a migrated database)
    if sql_log is not None:
        _trace_sql(sql_log)

    def call(step, method, path, h=None, **kw):
        r = c.request(method, path, headers=h, **kw)
        ctype = r.headers.get("content-type", "")
        body = _mask(r.json()) if ctype.startswith("application/json") else {"content_type": ctype, "bytes": len(r.content) > 0}
        log.append({"step": step, "call": f"{method} {path}", "status": r.status_code, "body": body})
        return r

    def j(r):
        return r.json()

    from app.modules.identity import mfa
    secrets, ahead = {}, [0.0]
    mfa.clock = lambda: time.time() + ahead[0]   # each code from a step not used yet, as a later login's would be

    def code(email):
        ahead[0] += mfa.STEP
        return mfa.totp(secrets[email], mfa.clock())

    def token(email, pw="supersecret1"):
        """Signs in; an admin or approver enrols at the first login (0.2.3), then answers a code."""
        r = call(f"login {email}", "POST", "/auth/login", data={"username": email, "password": pw})
        step, ticket = r.json().get("mfa"), r.json().get("mfa_token")
        if step == "enrol":
            secrets[email] = call(f"enrol {email}", "POST", "/auth/login/enrol", json={"mfa_token": ticket}).json()["secret"]
            r = call(f"enrol confirm {email}", "POST", "/auth/login/enrol/confirm",
                     json={"mfa_token": ticket, "code": code(email)})
        elif step == "code":
            r = call(f"code {email}", "POST", "/auth/login/code", json={"mfa_token": ticket, "code": code(email)})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    call("health", "GET", "/health")
    call("no token", "GET", "/items")
    call("bad token", "GET", "/items", {"Authorization": "Bearer nope"})
    call("signup A", "POST", "/auth/register-tenant", json={"company": "Acme", "email": "Admin@Acme.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    call("signup duplicate", "POST", "/auth/register-tenant", json={"company": "Acme 2", "email": "admin@acme.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    call("signup long password", "POST", "/auth/register-tenant", json={"company": "Acme 3", "email": "x@acme.com", "password": "p" * 73, "gstin": "27AAPFU0939F1ZV"})
    call("login wrong password", "POST", "/auth/login", data={"username": "admin@acme.com", "password": "wrongwrong1"})
    a = token("admin@acme.com")
    call("me", "GET", "/me", a)

    steel = j(call("item steel", "POST", "/items", a, json={"sku": "STEEL", "name": "Steel", "kind": "raw", "reorder_level": "500", "gst_rate": "18"}))["id"]
    bolt = j(call("item bolt", "POST", "/items", a, json={"sku": "BOLT", "name": "Bolt", "kind": "raw", "uom": "pcs", "gst_rate": "18"}))["id"]
    widget = j(call("item widget", "POST", "/items", a, json={"sku": "WIDGET", "name": "Widget", "kind": "finished", "sale_price": "500", "gst_rate": "18"}))["id"]
    call("item duplicate", "POST", "/items", a, json={"sku": "STEEL", "name": "Steel again", "kind": "raw", "gst_rate": "18"})
    call("item bad kind", "POST", "/items", a, json={"sku": "X", "name": "X", "kind": "liquid", "gst_rate": "18"})
    call("item out of range", "POST", "/items", a, json={"sku": "Y", "name": "Y", "kind": "raw", "sale_price": "1e20", "gst_rate": "18"})
    wh = j(call("warehouse", "POST", "/warehouses", a, json={"code": "MAIN", "name": "Main"}))["id"]
    call("warehouse duplicate", "POST", "/warehouses", a, json={"code": "MAIN", "name": "Main again"})
    vendor = j(call("vendor", "POST", "/partners", a, json={"kind": "vendor", "name": "SteelCo", "gstin": "19ABCDE1234F1ZX"}))["id"]
    cust = j(call("customer", "POST", "/partners", a, json={"kind": "customer", "name": "BuyerCo", "state_code": "27"}))["id"]
    call("bom bad: raw item", "POST", "/boms", a, json={"item_id": steel, "lines": [{"component_id": bolt, "qty": "1"}]})
    call("bom bad: missing item", "POST", "/boms", a, json={"item_id": widget, "lines": [{"component_id": 999, "qty": "1"}]})
    call("bom", "POST", "/boms", a, json={"item_id": widget, "output_qty": "1", "lines": [
        {"component_id": steel, "qty": "2"}, {"component_id": bolt, "qty": "4"}]})
    call("bom duplicate", "POST", "/boms", a, json={"item_id": widget, "lines": [{"component_id": steel, "qty": "1"}]})
    for path in ("/items", "/warehouses", "/partners", "/partners?kind=vendor"):
        call(f"list {path}", "GET", path, a)

    uid = {}
    for email, role in (("p1@acme.com", "purchaser"), ("p2@acme.com", "purchaser"), ("w1@acme.com", "warehouse"),
                        ("s1@acme.com", "sales"), ("acc@acme.com", "accountant")):
        uid[email] = j(call(f"user {role}", "POST", "/users", a, json={"email": email, "password": "supersecret1", "role": role}))["id"]
    call("user bad role", "POST", "/users", a, json={"email": "z@acme.com", "password": "supersecret1", "role": "boss"})
    call("user duplicate", "POST", "/users", a, json={"email": "P1@acme.com", "password": "supersecret1", "role": "sales"})
    p1, p2, w1, s1, acc = (token(e) for e in ("p1@acme.com", "p2@acme.com", "w1@acme.com", "s1@acme.com", "acc@acme.com"))
    call("me purchaser", "GET", "/me", p1)
    call("purchaser cannot create items", "POST", "/items", p1, json={"sku": "Z", "name": "Z", "kind": "raw", "gst_rate": "18"})

    po_body = {"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "100", "unit_price": "10.5"},
                                              {"item_id": bolt, "qty": "400", "unit_price": "1"}]}
    po = j(call("po create", "POST", "/purchase-orders", {**p1, "Idempotency-Key": "po-1"}, json=po_body))
    call("po create retry", "POST", "/purchase-orders", {**p1, "Idempotency-Key": "po-1"}, json=po_body)
    call("po key reused, other body", "POST", "/purchase-orders", {**p1, "Idempotency-Key": "po-1"},
         json={**po_body, "lines": po_body["lines"][:1]})
    call("po key reused, other user", "POST", "/purchase-orders", {**p2, "Idempotency-Key": "po-1"}, json=po_body)
    call("po bad vendor", "POST", "/purchase-orders", p1, json={**po_body, "vendor_id": cust})
    call("po bad item", "POST", "/purchase-orders", p1, json={"vendor_id": vendor, "lines": [{"item_id": 999, "qty": "1", "unit_price": "1"}]})
    call("po qty out of range", "POST", "/purchase-orders", p1, json={"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "0", "unit_price": "1"}]})
    call("po list", "GET", "/purchase-orders", p1)
    call("po list filtered", "GET", f"/purchase-orders?status=draft&vendor_id={vendor}&limit=5&offset=0", p1)
    call("po get", "GET", f"/purchase-orders/{po['id']}", p1)
    call("po get missing", "GET", "/purchase-orders/999", p1)
    call("po approve own", "POST", f"/purchase-orders/{po['id']}/approve", p1)
    call("po approve by other purchaser", "POST", f"/purchase-orders/{po['id']}/approve", p2)
    call("po approve again", "POST", f"/purchase-orders/{po['id']}/approve", a)
    recv = {"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "60"}]}
    call("po receive by purchaser", "POST", f"/purchase-orders/{po['id']}/receive", p1, json=recv)
    call("po receive partial", "POST", f"/purchase-orders/{po['id']}/receive", {**w1, "Idempotency-Key": "rcv-1"}, json=recv)
    call("po receive retry", "POST", f"/purchase-orders/{po['id']}/receive", {**w1, "Idempotency-Key": "rcv-1"}, json=recv)
    call("po over-receipt", "POST", f"/purchase-orders/{po['id']}/receive", w1,
         json={"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "41"}]})
    call("po receive unknown line", "POST", f"/purchase-orders/{po['id']}/receive", w1,
         json={"warehouse_id": wh, "lines": [{"line_id": 999, "qty": "1"}]})
    call("po receive rest", "POST", f"/purchase-orders/{po['id']}/receive", w1,
         json={"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "40"},
                                             {"line_id": po["lines"][1]["id"], "qty": "400"}]})
    call("po pay by purchaser", "POST", f"/purchase-orders/{po['id']}/payments", p1, json={"amount": "10"})
    call("po pay partial", "POST", f"/purchase-orders/{po['id']}/payments", {**acc, "Idempotency-Key": "pay-1"}, json={"amount": "500"})
    call("po pay too much", "POST", f"/purchase-orders/{po['id']}/payments", acc, json={"amount": "999999"})
    po2 = j(call("po2 create", "POST", "/purchase-orders", p1, json={"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "1", "unit_price": "1"}]}))
    call("po2 pay before receipt", "POST", f"/purchase-orders/{po2['id']}/payments", acc, json={"amount": "1"})
    call("po2 reject short reason", "POST", f"/purchase-orders/{po2['id']}/reject", p2, json={"reason": "no"})
    call("po2 reject", "POST", f"/purchase-orders/{po2['id']}/reject", p2, json={"reason": "not needed"})
    call("po2 reject again", "POST", f"/purchase-orders/{po2['id']}/reject", p2, json={"reason": "not needed"})
    po3 = j(call("po3 create", "POST", "/purchase-orders", p1, json={"vendor_id": vendor, "lines": [{"item_id": bolt, "qty": "5", "unit_price": "2"}]}))
    call("po3 cancel by other purchaser", "POST", f"/purchase-orders/{po3['id']}/cancel", p2, json={"reason": "changed mind"})
    call("po3 cancel", "POST", f"/purchase-orders/{po3['id']}/cancel", p1, json={"reason": "changed mind"})
    big = j(call("po4 over limit", "POST", "/purchase-orders", p1, json={"vendor_id": vendor, "lines": [{"item_id": steel, "qty": "20000", "unit_price": "10"}]}))
    call("po4 approve over limit", "POST", f"/purchase-orders/{big['id']}/approve", p2)

    mo = j(call("mo create", "POST", "/production-orders", w1, json={"item_id": widget, "warehouse_id": wh, "qty": "5"}))
    call("mo create raw item", "POST", "/production-orders", w1, json={"item_id": steel, "warehouse_id": wh, "qty": "5"})
    call("mo create bad warehouse", "POST", "/production-orders", w1, json={"item_id": widget, "warehouse_id": 999, "qty": "5"})
    call("mo requirements", "GET", f"/production-orders/{mo['id']}/requirements", w1)
    call("mo complete before release", "POST", f"/production-orders/{mo['id']}/complete", w1)
    call("mo release", "POST", f"/production-orders/{mo['id']}/release", w1)
    call("mo complete", "POST", f"/production-orders/{mo['id']}/complete", {**w1, "Idempotency-Key": "mo-1"})
    call("mo complete retry", "POST", f"/production-orders/{mo['id']}/complete", {**w1, "Idempotency-Key": "mo-1"})
    call("mo complete again", "POST", f"/production-orders/{mo['id']}/complete", w1)
    mo2 = j(call("mo2 create", "POST", "/production-orders", w1, json={"item_id": widget, "warehouse_id": wh, "qty": "1000"}))
    call("mo2 release", "POST", f"/production-orders/{mo2['id']}/release", w1)
    call("mo2 complete short", "POST", f"/production-orders/{mo2['id']}/complete", w1)
    call("mo list", "GET", "/production-orders", acc)
    call("mo list filtered", "GET", "/production-orders?status=completed", acc)
    call("mo get", "GET", f"/production-orders/{mo['id']}", acc)
    call("mo get missing", "GET", "/production-orders/999", acc)
    call("mo requirements by accountant", "GET", f"/production-orders/{mo['id']}/requirements", acc)

    so_body = {"customer_id": cust, "warehouse_id": wh, "lines": [{"item_id": widget, "qty": "3", "unit_price": "333.33"}]}
    so = j(call("so create", "POST", "/sales-orders", {**s1, "Idempotency-Key": "so-1"}, json=so_body))
    call("so create retry", "POST", "/sales-orders", {**s1, "Idempotency-Key": "so-1"}, json=so_body)
    call("so bad customer", "POST", "/sales-orders", s1, json={**so_body, "customer_id": vendor})
    call("so bad warehouse", "POST", "/sales-orders", s1, json={**so_body, "warehouse_id": 999})
    call("so zero price by sales", "POST", "/sales-orders", s1, json={**so_body, "lines": [{"item_id": widget, "qty": "1", "unit_price": "0"}]})
    call("so ship before confirm", "POST", f"/sales-orders/{so['id']}/ship", s1)
    call("so confirm", "POST", f"/sales-orders/{so['id']}/confirm", s1)
    call("so ship", "POST", f"/sales-orders/{so['id']}/ship", {**s1, "Idempotency-Key": "ship-1"})
    call("so invoice", "POST", f"/sales-orders/{so['id']}/invoice", s1)
    call("so pay partial", "POST", f"/sales-orders/{so['id']}/payments", acc, json={"amount": "100"})
    call("so pay too much", "POST", f"/sales-orders/{so['id']}/payments", acc, json={"amount": "999999"})
    call("so pay rest", "POST", f"/sales-orders/{so['id']}/payments", acc, json={"amount": "1079.99"})
    so2 = j(call("so2 too many", "POST", "/sales-orders", s1, json={**so_body, "lines": [{"item_id": widget, "qty": "50", "unit_price": "1"}]}))
    call("so2 confirm", "POST", f"/sales-orders/{so2['id']}/confirm", s1)
    call("so2 ship short", "POST", f"/sales-orders/{so2['id']}/ship", s1)
    call("so list", "GET", "/sales-orders", s1)
    call("so list filtered", "GET", f"/sales-orders?status=paid&customer_id={cust}", s1)
    call("so get", "GET", f"/sales-orders/{so['id']}", s1)
    call("so get missing", "GET", "/sales-orders/999", s1)

    for path in ("/reports/stock", "/reports/shortages", "/reports/trial-balance", "/reports/profit-and-loss",
                 "/reports/stock-ledger/reconcile", "/reports/audit?limit=200"):
        call(f"report {path}", "GET", path, a)
    call("report forbidden", "GET", "/reports/trial-balance", s1)
    call("audit forbidden", "GET", "/reports/audit", acc)

    call("signup B", "POST", "/auth/register-tenant", json={"company": "Bravo", "email": "admin@bravo.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    b = token("admin@bravo.com")
    call("B sees no items", "GET", "/items", b)
    call("B cannot read A's PO", "GET", f"/purchase-orders/{po['id']}", b)
    call("B cannot use A's vendor", "POST", "/purchase-orders", b, json=po_body)
    call("B cannot ship A's SO", "POST", f"/sales-orders/{so['id']}/ship", b)
    call("B cannot deactivate A's user", "POST", f"/users/{uid['p1@acme.com']}/deactivate", b)
    call("B stock report", "GET", "/reports/stock", b)

    call("import template", "GET", "/imports/template", b)
    good = _workbook({
        "Items": [["sku", "name", "kind", "uom", "reorder_level", "sale_price"], ["RICE", "Rice", "raw", "kg", 50, 0],
                  ["OIL", "Oil", "raw", "l", 0, 0], ["SNACK", "Snack", "finished", "pcs", 0, 20.5]],
        "Partners": [["kind", "name", "gstin"], ["vendor", "Farm Co", None], ["customer", "Shop Co", "19ABCDE1234F1Z5"]],
        "Warehouses": [["code", "name"], ["W1", "Godown"]],
        "BOMs": [["finished_sku", "output_qty", "component_sku", "qty"], ["SNACK", 10, "RICE", 2], ["SNACK", 10, "OIL", 0.5]],
        "OpeningStock": [["sku", "warehouse_code", "qty", "unit_cost"], ["RICE", "W1", 100, 40], ["OIL", "W1", 20, 120.125]]})
    bad = _workbook({"Items": [["sku", "name", "kind"], ["", "No sku", "gas"]], "Mystery": [["a"], [1]],
                     "OpeningStock": [["sku", "warehouse_code", "qty", "unit_cost"], ["NOPE", "W9", -1, "x"]]})
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    call("import preview", "POST", "/imports/preview", b, files={"file": ("a.xlsx", good, xlsx)})
    call("import commit", "POST", "/imports/commit", b, files={"file": ("a.xlsx", good, xlsx)})
    call("import again", "POST", "/imports/commit", b, files={"file": ("a.xlsx", good, xlsx)})
    call("import with errors", "POST", "/imports/commit", b, files={"file": ("b.xlsx", bad, xlsx)})
    call("import not excel", "POST", "/imports/preview", b, files={"file": ("c.xlsx", b"not a workbook", xlsx)})
    call("import forbidden", "POST", "/imports/preview", s1, files={"file": ("a.xlsx", good, xlsx)})
    for path in ("/items", "/partners", "/warehouses", "/reports/stock", "/reports/trial-balance",
                 "/reports/stock-ledger/reconcile"):
        call(f"B after import {path}", "GET", path, b)

    me_a = j(call("me again", "GET", "/me", a))["id"]
    call("deactivate self", "POST", f"/users/{me_a}/deactivate", a)
    call("deactivate missing", "POST", "/users/999/deactivate", a)
    call("deactivate p2", "POST", f"/users/{uid['p2@acme.com']}/deactivate", a)
    call("deactivated user", "GET", "/me", p2)
    call("deactivated login", "POST", "/auth/login", data={"username": "p2@acme.com", "password": "supersecret1"})
    call("audit after all", "GET", "/reports/audit", a)
    c.__exit__(None, None, None)
    return json.dumps(log, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?([+-]\d\d:\d\d|Z)?")


def _param(v):
    if isinstance(v, datetime):
        return "<time>"
    if isinstance(v, str) and v.startswith("$2b$"):
        return "<bcrypt>"
    if isinstance(v, (dict, list)):
        v = json.dumps(v, sort_keys=True, default=str)
    return _TIME.sub("<time>", v) if isinstance(v, str) else v


def _trace_sql(sql_log: list) -> None:
    from sqlalchemy import event

    def norm(p):
        if isinstance(p, dict):
            return {k: norm(v) for k, v in p.items()}
        if isinstance(p, (list, tuple)):
            return [norm(v) for v in p]
        return _param(p)

    def on_execute(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(" ".join(statement.split()) + "  -- " + json.dumps(norm(parameters), default=str, sort_keys=True))

    event.listen(main.engine, "before_cursor_execute", on_execute)
    for name in ("commit", "rollback"):
        event.listen(main.engine, name, lambda conn, _n=name.upper(): sql_log.append(f"-- {_n}"))


def sqltrace() -> str:
    """The transcript's SQL in execution order, with parameters (timestamps and hashes masked).
    Statements of one flush may come in any order (SQLAlchemy sorts unrelated tables by module.Class name),
    so each run of consecutive INSERT/UPDATE/DELETE is sorted; SELECTs (and FOR UPDATE locks) keep their order."""
    sql_log: list[str] = []
    transcript(sql_log)
    out, run = [], []
    for line in sql_log:
        if line.split(" ", 1)[0] in ("INSERT", "UPDATE", "DELETE"):
            run.append(line)
            continue
        out += sorted(run)
        run = []
        out.append(line)
    return "\n".join(out + sorted(run)) + "\n"


if __name__ == "__main__":
    commands = {"routes": routes, "api": api, "ddl": ddl, "transcript": transcript, "sqltrace": sqltrace}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdout.write(commands[sys.argv[1]]())
