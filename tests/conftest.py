"""Test database: on PostgreSQL every test gets a fresh database cloned from a template built by
`alembic upgrade head`, so tests run on the real schema with every trigger, constraint and alembic_version.
Rows are never deleted to reset state (the append-only triggers forbid it): each test's database is dropped.
Without TEST_DATABASE_URL the suite runs on SQLite (create_all, no triggers) for quick local runs only.

`pytest -n auto` runs the suite in parallel (pytest-xdist): every worker is a process of its own, with its own run
id, template, per-test database and lock, so workers never share a database. A test marked `alone` (timing) runs
with no other test running; tests in one `xdist_group` run on one worker, one after another (pytest.ini)."""
import base64
import io
import itertools
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
TEST_URL = os.getenv("TEST_DATABASE_URL") or ""
ON_PG = TEST_URL.startswith("postgresql")

# Every PostgreSQL database a run creates is named erp_pytest_<run id>_<worker>_<purpose>. The run holds a session
# advisory lock on its id while it lives, so a later run can tell a crashed run's leftovers (lock free) from a live
# run's. Under pytest-xdist each worker is a run of its own: its own id and lock, and its worker id in every name.
DB_PREFIX = "erp_pytest_"
RUN_ID = f"{secrets.randbelow(2**31):08x}"     # < 2**31: fits the int4 key of pg_advisory_lock(int, int)
WORKER = os.getenv("PYTEST_XDIST_WORKER") or "main"   # gw0, gw1, ... under pytest-xdist
LOCK_CLASS = 0x45525054                         # "ERPT": first key of the advisory lock, namespaces our locks
_OUR_DB = re.compile(rf"{DB_PREFIX}([0-9a-f]{{8}})_[a-z0-9_]+")
TEMPLATE_DB, WORK_DB = f"{DB_PREFIX}{RUN_ID}_{WORKER}_template", f"{DB_PREFIX}{RUN_ID}_{WORKER}_work"
_scratch_numbers = itertools.count(1)


def pg_url(database: str) -> str:
    return make_url(TEST_URL).set(database=database).render_as_string(hide_password=False)


def scratch_db_name() -> str:
    """A unique name for a database a test creates itself (needs the pg_admin fixture, which holds the run lock)."""
    return f"{DB_PREFIX}{RUN_ID}_{WORKER}_scratch{next(_scratch_numbers)}"


if ON_PG:
    os.environ["DATABASE_URL"] = pg_url(WORK_DB)  # the app's engine; the database behind it is new per test
else:
    os.environ["DATABASE_URL"] = TEST_URL or f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ.setdefault("ENV", "dev")
os.environ["ALLOW_SIGNUP"] = "true"  # tests sign companies up through the API; it is off unless set
# Email goes to the outbox table, never to a mail server, whatever the shell has set (app/core/mail.py).
os.environ["EMAIL_BACKEND"] = "outbox"
for _name in [n for n in os.environ if n.startswith("SMTP_") or n == "PUBLIC_URL"]:
    del os.environ[_name]
# Rate limits in this process's memory unless a test chooses Redis (TEST_REDIS_URL, below), whatever the shell has set.
for _name in ("RATE_LIMIT_BACKEND", "REDIS_URL", "RATE_LIMIT_PREFIX"):
    os.environ.pop(_name, None)
TEST_REDIS_URL = os.getenv("TEST_REDIS_URL") or ""   # a Redis or Valkey for the tests of the Redis limiter (0.2.4)
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-32+chars"
os.environ["MFA_ENCRYPTION_KEY"] = "5ec0" * 16   # 64 hex characters: encrypts two-factor secrets (tests only)
os.environ.pop("MFA_ENCRYPTION_KEYS_OLD", None)
APP_DB_URL = os.environ["DATABASE_URL"]

import pytest
from fastapi.testclient import TestClient

from app.core.db import Base, engine
from app.main import app
from app.modules.identity import mfa


def _drop_crashed_runs_databases(admin):
    """Drops databases left by runs that died (only names of our exact pattern, only when their run's lock is free).
    Safe while other runs or other workers of this run are live: each holds its own run's lock from before it creates
    a database until after it has dropped them all, so their databases are never taken for leftovers. Two workers
    cleaning up at once cannot both take a dead run's lock: one drops its databases, the other skips them."""
    names = admin.execute(sa.text("SELECT datname FROM pg_database WHERE starts_with(datname, :p)"),
                          {"p": DB_PREFIX}).scalars().all()
    for name in names:
        m = _OUR_DB.fullmatch(name)
        if not m or m.group(1) == RUN_ID or int(m.group(1), 16) >= 2**31:
            continue
        key = {"c": LOCK_CLASS, "k": int(m.group(1), 16)}
        if admin.execute(sa.text("SELECT pg_try_advisory_lock(:c, :k)"), key).scalar():  # that run is gone
            try:
                admin.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            finally:
                admin.execute(sa.text("SELECT pg_advisory_unlock(:c, :k)"), key)


@pytest.fixture(scope="session")
def pg_admin():
    """PostgreSQL only: an autocommit connection to the `postgres` database that holds this run's lock for the
    whole session. Drops crashed runs' leftovers first, and every database of this run at the end."""
    if not ON_PG:
        pytest.skip("needs PostgreSQL (TEST_DATABASE_URL)")
    eng = sa.create_engine(pg_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    admin = eng.connect()
    if not admin.execute(sa.text("SELECT pg_try_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": int(RUN_ID, 16)}).scalar():
        admin.close()   # another live run drew the same random id (about 1 in 2**31): its databases are not ours
        pytest.exit(f"run id {RUN_ID} is in use by another live test run; run the tests again", returncode=3)
    _drop_crashed_runs_databases(admin)
    try:
        yield admin
    finally:
        engine.dispose()
        mine = admin.execute(sa.text("SELECT datname FROM pg_database WHERE starts_with(datname, :p)"),
                             {"p": f"{DB_PREFIX}{RUN_ID}_"}).scalars().all()
        for name in mine:
            admin.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.execute(sa.text("SELECT pg_advisory_unlock(:c, :k)"), {"c": LOCK_CLASS, "k": int(RUN_ID, 16)})
        admin.close()
        eng.dispose()


@pytest.fixture(scope="session")
def pg_template(pg_admin):
    """Built once per run the way production builds its schema: `alembic upgrade head` on an empty database."""
    pg_admin.execute(sa.text(f'CREATE DATABASE "{TEMPLATE_DB}"'))
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT,
                       env={**os.environ, "DATABASE_URL": pg_url(TEMPLATE_DB)},
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
    assert r.returncode == 0, f"alembic upgrade head failed on the test template:\n{r.stdout}\n{r.stderr}"
    return TEMPLATE_DB


@pytest.fixture
def fresh_db(request):
    """A new, empty database for one test. PostgreSQL: cloned from the migrated template (about 1 s with the default
    WAL_LOG strategy; FILE_COPY and cloning ahead in a background thread both measured slower), dropped afterwards."""
    if not ON_PG:
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        yield
        return
    admin, template = request.getfixturevalue("pg_admin"), request.getfixturevalue("pg_template")
    admin.execute(sa.text(f'CREATE DATABASE "{WORK_DB}" TEMPLATE "{template}"'))
    try:
        yield
    finally:
        engine.dispose()  # pooled connections point at the database that is about to go
        admin.execute(sa.text(f'DROP DATABASE IF EXISTS "{WORK_DB}" WITH (FORCE)'))


# ---- tests marked `alone` (timing): no other test runs at the same time, also under pytest -n
ALONE_WAIT = 3600   # seconds a test may wait for the others: longer than any test runs


class RunLock:
    """A readers-writer lock shared by the workers of one parallel run: a SQLite file in rollback-journal mode. Every
    test holds a shared lock (an open read transaction); a test marked `alone` takes it exclusively. While an
    exclusive request waits, SQLite's PENDING lock keeps new readers out, so an `alone` test starts as soon as the
    tests already running end, and holds the others back until it ends. Standard library only, any OS."""

    def __init__(self, path, wait: float = ALONE_WAIT):
        self.db = sqlite3.connect(path, timeout=wait, isolation_level=None)   # timeout: SQLite's busy wait
        self.db.execute("CREATE TABLE IF NOT EXISTS lock (x)")

    def together(self):
        self.db.execute("BEGIN")
        try:
            self.db.execute("SELECT count(*) FROM lock").fetchone()   # a read: holds a SHARED lock until release
        except sqlite3.OperationalError:
            self.db.execute("ROLLBACK")
            raise

    def alone(self):
        self.db.execute("BEGIN EXCLUSIVE")

    def release(self):
        self.db.execute("ROLLBACK")

    def close(self):
        self.db.close()


def run_lock_path(config) -> Path | None:
    """The run's lock file under pytest-xdist (one per run, from the id every worker of it shares), else None."""
    worker = getattr(config, "workerinput", None)
    return Path(tempfile.gettempdir()) / f"{DB_PREFIX}{worker['testrunuid']}.lock" if worker else None


@pytest.fixture(scope="session")
def _run_lock(request):
    path = run_lock_path(request.config)
    lock = RunLock(path) if path else None
    yield lock
    if lock:
        lock.close()


@pytest.fixture(autouse=True)
def _alone_or_together(request, _run_lock):
    """Autouse, so it is set up before the test's other function fixtures (its database included)."""
    if _run_lock is None:   # one process: tests run one at a time anyway
        yield
        return
    _run_lock.alone() if request.node.get_closest_marker("alone") else _run_lock.together()
    try:
        yield
    finally:
        _run_lock.release()


def pytest_configure(config):
    """The controller of a parallel run picks the id its workers share (xdist uses a given --testrunuid), so that it
    can remove the run's lock file at the end."""
    if not hasattr(config, "workerinput") and getattr(config.option, "numprocesses", None) \
            and getattr(config.option, "testrunuid", "") is None:
        config.option.testrunuid = uuid.uuid4().hex


def pytest_unconfigure(config):
    if not hasattr(config, "workerinput") and getattr(config.option, "testrunuid", None):
        (Path(tempfile.gettempdir()) / f"{DB_PREFIX}{config.option.testrunuid}.lock").unlink(missing_ok=True)


_redis_prefixes = itertools.count()
needs_redis = pytest.mark.skipif(not TEST_REDIS_URL, reason="needs TEST_REDIS_URL, a Redis or Valkey server")


def redis_prefix() -> str:
    """Key names of one test's Redis limiter: parallel workers and runs share the server, never a key."""
    return f"erp-test:{RUN_ID}:{WORKER}:{next(_redis_prefixes)}:"


@pytest.fixture
def redis_window():
    """A Redis limiter of its own for this test (TEST_REDIS_URL); its keys go afterwards."""
    from app.core.ratelimit import RedisWindow
    if not TEST_REDIS_URL:
        pytest.skip("needs TEST_REDIS_URL, a Redis or Valkey server")
    window = RedisWindow(TEST_REDIS_URL, redis_prefix(), os.environ["SECRET_KEY"])
    yield window
    window.reset()


@pytest.fixture
def limiter_backend(request):
    """The app's limiter for this test: "memory" (in this process) or "redis" (TEST_REDIS_URL), as parametrized
    with indirect=True; the existing limit tests run on both (roadmap 0.2.4)."""
    from app.core import ratelimit
    new = ratelimit.SlidingWindow() if request.param == "memory" else request.getfixturevalue("redis_window")
    before = ratelimit.current()
    ratelimit.use(new)
    yield request.param
    ratelimit.use(before)


BOTH_LIMITERS = pytest.mark.parametrize("limiter_backend", ["memory", "redis"], indirect=True)


@pytest.fixture
def client(fresh_db):
    from app.core import ratelimit
    ratelimit.current().reset()
    with TestClient(app) as c:
        c.mfa_secrets = {}   # email -> TOTP secret, for the users of this test who turned two-factor on
        yield c


COMPANY_GSTIN = "27AAPFU0939F1ZV"   # Maharashtra (27), the published example GSTIN: every test company's (roadmap 1.4)


def gstin(state: str = "27", pan: str = "ABCDE1234F") -> str:
    """A valid GSTIN registered in state (its check character computed)."""
    from app.core.gst import gstin_check_char
    body = f"{state}{pan}1Z"
    return body + gstin_check_char(body)


def signup(client, company="Acme Mfg", email="admin@acme.com", gstin=COMPANY_GSTIN):
    r = client.post("/auth/register-tenant", json={"company": company, "email": email, "password": "supersecret1",
                                                    "gstin": gstin})
    assert r.status_code == 201, r.text
    return login(client, email)


def login(client, email, password="supersecret1"):
    return {"Authorization": f"Bearer {login_response(client, email, password).json()['access_token']}"}


def login_response(client, email, password="supersecret1"):
    """Signs in as a person would; returns the answer that starts the session (access token, refresh cookie). With
    two-factor on, the code step gets a fresh code; an admin or approver without it enrols first (the new secret is
    kept for their later logins, and the backup codes are in this answer)."""
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    step, ticket = r.json().get("mfa"), r.json().get("mfa_token")
    if step == "code":
        r = client.post("/auth/login/code", json={"mfa_token": ticket, "code": fresh_code(client.mfa_secrets[email])})
    elif step == "enrol":
        setup = client.post("/auth/login/enrol", json={"mfa_token": ticket})
        assert setup.status_code == 200, setup.text
        client.mfa_secrets[email] = setup.json()["secret"]
        r = client.post("/auth/login/enrol/confirm", json={"mfa_token": ticket,
                                                           "code": fresh_code(client.mfa_secrets[email])})
    assert r.status_code == 200, r.text
    return r


# ---- two-factor codes (roadmap 0.2.3). next_step() moves the app's TOTP clock (mfa.clock) one 30-second step on, so
# every code a helper makes is from a step no login has used yet, as a login a minute later would be; a code used
# twice is still refused.
_totp_ahead = [0.0]
mfa.clock = lambda: time.time() + _totp_ahead[0]


def next_step() -> float:
    """Moves the app's TOTP clock one step on and returns its time."""
    _totp_ahead[0] += mfa.STEP
    return mfa.clock()


def fresh_code(secret: str) -> str:
    return mfa.totp(secret, next_step())


def _groups(s: str) -> list[str]:
    return [s[i:i + 4] for i in range(0, len(s), 4)]


# TOTP secrets as people paste them (BOOTSTRAP_TOTP_SECRET, SMOKE_TOTP_SECRET): mfa.parse_secret and its standard-library
# copy in scripts/smoke_e2e.py must read each one the same way. label -> (text given, the secret as stored).
_S = base64.b32encode(b"0123456789abcdefghij").decode()      # 20 bytes: 32 characters, no padding
_L = base64.b32encode(b"0123456789abcdefghijk").decode()     # 21 bytes: 34 characters and 6 "=" of padding
PASTED_SECRETS = {
    "CR LF at the end (pasted from Notepad)": (_S + "\r\n", _S),
    "LF at the end": (_S + "\n", _S),
    "spaces in groups of 4": (" ".join(_groups(_S)), _S),
    "tabs and spaces around": ("\t " + _S + " \t", _S),
    "lowercase": (_S.lower(), _S),
    "lowercase groups over two lines": (" ".join(_groups(_S.lower())[:4]) + "\r\n" + " ".join(_groups(_S.lower())[4:]), _S),
    "no-break spaces between groups": ("\u00a0".join(_groups(_S)), _S),
    "no padding": (_L.rstrip("="), _L.rstrip("=")),
    "with padding": (_L, _L.rstrip("=")),
    "lowercase, no padding, CR LF": (_L.rstrip("=").lower() + "\r\n", _L.rstrip("=")),
}
# label -> (text given, why it is refused: lengths only, never the value)
REFUSED_SECRETS = {
    "too short (10 bytes)": (base64.b32encode(b"0123456789").decode(),
                             "it decodes to 10 bytes (16 characters without whitespace or padding)"),
    "too short (19 bytes)": (base64.b32encode(b"0123456789abcdefghi").decode() + "\r\n",
                             "it decodes to 19 bytes (31 characters without whitespace or padding)"),
    "invalid characters": (_S[:30] + "0!", "it does not decode as base32 (32 characters without whitespace or "
                                           "padding, 2 of them not A-Z or 2-7)"),
    "a character outside ASCII": (_S[:31] + "\u00e9", "it does not decode as base32 (32 characters without "
                                                      "whitespace or padding, 1 of them not A-Z or 2-7)"),
    "padding in the middle": (_S[:16] + "=" + _S[16:], "it does not decode as base32 (33 characters without "
                                                      "whitespace or padding, 1 of them not A-Z or 2-7)"),
    "a length base32 cannot have": (_S + "A", "it does not decode as base32 (33 characters without whitespace or "
                                              "padding: no base32 value has that length)"),
    "only whitespace": (" \r\n", "it decodes to 0 bytes (0 characters without whitespace or padding)"),
}


def assert_secret_not_in(message: str, text: str):
    """A refused secret is described by its lengths only: no 4 characters in a row of it appear in the message."""
    for s in {text, "".join(text.split()), "".join(text.split()).upper()}:
        for i in range(len(s) - 3):
            assert s[i:i + 4] not in message, f"part of the secret is in: {message}"


def enable_mfa(client, h) -> tuple[str, list[str]]:
    """Turns two-factor authentication on for the user of h (setup, then a code); returns the secret and the backup
    codes, and keeps the secret for login()."""
    r = client.post("/auth/mfa/setup", headers=h)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = client.post("/auth/mfa/confirm", headers=h, json={"code": fresh_code(secret)})
    assert r.status_code == 200, r.text
    client.mfa_secrets[client.get("/me", headers=h).json()["email"]] = secret
    return secret, r.json()["backup_codes"]


@pytest.fixture
def world(client):
    """A tenant with a raw item, a finished item + BOM, vendor, customer, warehouse."""
    h = signup(client)
    mk = lambda path, body: client.post(path, json=body, headers=h).json()["id"]
    steel = mk("/items", {"sku": "STEEL", "name": "Steel rod", "kind": "raw", "reorder_level": "50", "gst_rate": "18"})
    bolt = mk("/items", {"sku": "BOLT", "name": "Bolt", "kind": "raw", "gst_rate": "18"})
    widget = mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "finished", "sale_price": "500", "gst_rate": "18"})
    wh = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    vendor = mk("/partners", {"kind": "vendor", "name": "SteelCo", "state_code": "27"})      # the company's state
    cust = mk("/partners", {"kind": "customer", "name": "BuyerCo", "state_code": "27"})
    mk("/boms", {"item_id": widget, "output_qty": "1", "lines": [
        {"component_id": steel, "qty": "2"}, {"component_id": bolt, "qty": "4"}]})
    return dict(h=h, steel=steel, bolt=bolt, widget=widget, wh=wh, vendor=vendor, cust=cust)


def stock_up(client, w, steel_qty="100", bolt_qty="400", steel_price="10", bolt_price="1"):
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": steel_qty, "unit_price": steel_price},
        {"item_id": w["bolt"], "qty": bolt_qty, "unit_price": bolt_price}]}).json()
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]})
    assert r.status_code == 200, r.text
    return po


def bill_received(client, w, po_id, posting_date=None, ref=None, h=None) -> dict:
    """Bills, at the PO prices, everything received on PO po_id and not billed yet: a matched bill, so it posts at once
    (posting_date, default the company's today), owing the supplier what was received (0.2.7). Dated (the supplier's
    invoice date) like the PO's last receipt. The bill."""
    po = client.get(f"/purchase-orders/{po_id}", headers=w["h"]).json()
    receipts = client.get(f"/purchase-orders/{po_id}/receipts", headers=w["h"]).json()
    bills = client.get(f"/purchase-orders/{po_id}/bills", headers=w["h"]).json()
    open_ = [(l, Decimal(l["received_qty"]) - Decimal(l["billed_qty"])) for l in po["lines"]]
    body = {"vendor_ref": ref or f"INV-{po_id}-{len(bills) + 1}", "bill_date": receipts[-1]["posting_date"],
            "lines": [{"line_id": l["id"], "qty": str(q), "unit_price": l["unit_price"]} for l, q in open_ if q > 0],
            **({"posting_date": posting_date} if posting_date else {})}
    r = client.post(f"/purchase-orders/{po_id}/bills", headers=h or w["h"], json=body)
    assert r.status_code == 201 and r.json()["status"] == "posted", r.text
    return r.json()


# ---- helpers used by several test files
def make_widgets(client, w, qty="10"):
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": qty}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=w["h"]).status_code == 200
    return mo, client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"])


def book(**sheets) -> bytes:
    """An .xlsx file for the Excel import: book(Items=[header, row, ...], ...), one sheet per keyword, in order."""
    from openpyxl import Workbook
    wb = Workbook(); wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO(); wb.save(out)
    return out.getvalue()


@pytest.fixture
def books_at(monkeypatch):
    """books_at("2026-11-30T18:30:00+00:00") sets the instant the books take as now (finance.clock). A posting's
    business date is the company's own date at that instant: in India (the default), 2026-12-01 here."""
    from app.modules.finance import service as finance

    def move(instant: str):
        when = datetime.fromisoformat(instant)
        monkeypatch.setattr(finance, "clock", lambda: when)
    return move


def posting_dates() -> tuple[set, set]:
    """{(ref_type, entry_date)} of every journal entry, and of every stock movement, in the test's database."""
    from app.core.db import SessionLocal
    from app.modules.finance.models import JournalEntry
    from app.modules.inventory.models import StockLedger
    with SessionLocal() as db:
        return ({(e.ref_type, e.entry_date) for e in db.scalars(sa.select(JournalEntry))},
                {(r.ref_type, r.entry_date) for r in db.scalars(sa.select(StockLedger))})


def posting_counts() -> tuple[int, int]:
    """How many journal entries and stock movements the test's database holds."""
    from app.core.db import SessionLocal
    from app.modules.finance.models import JournalEntry
    from app.modules.inventory.models import StockLedger
    with SessionLocal() as db:
        return tuple(db.scalar(sa.select(sa.func.count()).select_from(t)) for t in (JournalEntry, StockLedger))


def one_of_each(client, w, day) -> dict[str, tuple[str, dict]]:
    """In world w, a document waiting for each kind of posting, its earlier postings dated day:
    {kind: (path, body)}. POST the body, with a posting_date added, to the path to make that posting."""
    at = {"posting_date": day}

    def post(path, body=None):
        r = client.post(path, headers=w["h"], json=body)
        assert r.status_code in (200, 201), r.text
        return r.json()

    def bought(receive):
        po = post("/purchase-orders", {"vendor_id": w["vendor"], "lines": [
            {"item_id": w["steel"], "qty": "100", "unit_price": "10"}, {"item_id": w["bolt"], "qty": "400", "unit_price": "1"}]})
        post(f"/purchase-orders/{po['id']}/approve")
        receipt = {"warehouse_id": w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]}
        if receive:
            post(f"/purchase-orders/{po['id']}/receive", {**receipt, **at})
        return po, receipt

    def released():
        mo = post("/production-orders", {"item_id": w["widget"], "warehouse_id": w["wh"], "qty": "10"})
        post(f"/production-orders/{mo['id']}/release")
        return mo["id"]

    def sold(*steps):
        so = post("/sales-orders", {"customer_id": w["cust"], "warehouse_id": w["wh"],
                                    "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "500"}]})
        post(f"/sales-orders/{so['id']}/confirm")
        for step in steps:
            post(f"/sales-orders/{so['id']}/{step}", at)
        return so["id"]

    received, _ = bought(True)
    bill_received(client, w, received["id"], day)           # billed: payable
    unbilled, _ = bought(True)
    to_approve, _ = bought(True)
    held = post(f"/purchase-orders/{to_approve['id']}/bills", {"vendor_ref": f"INV-{to_approve['id']}", "bill_date": day,
                "lines": [{"line_id": to_approve["lines"][0]["id"], "qty": "100", "unit_price": "10.50"}]})
    assert held["status"] == "held"                          # 5% over the PO price: waits for approval
    pending, receipt = bought(False)
    post(f"/production-orders/{released()}/complete", at)     # 10 widgets to sell
    bill = {"vendor_ref": f"INV-{unbilled['id']}", "bill_date": day, "lines": [
        {"line_id": l["id"], "qty": l["qty"], "unit_price": l["unit_price"]} for l in unbilled["lines"]]}

    def returned(post_it):                                    # roadmap 1.7: an invoiced shipment, its return
        so = sold("ship", "invoice")
        [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
        path = f"/sales-orders/{so}/shipments/{s['id']}/returns"
        body = {"lines": [{"line_id": s["lines"][0]["id"], "qty": "1"}], "reason": "damaged in transit"}
        return (path, body) if not post_it else (so, post(path, {**body, **at}))

    so_back, ret = returned(True)

    def to_vendor(bill_it):                                   # roadmap 1.9: a received PO, billed or not, and its return
        po, _ = bought(True)
        if bill_it:
            bill_received(client, w, po["id"], day)
        [g] = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
        return (f"/purchase-orders/{po['id']}/returns",
                {"lines": [{"receipt_line_id": g["lines"][0]["id"], "qty": "1"}], "reason": "wrong grade"})

    advance = post("/receipts", {"customer_id": w["cust"], "amount": "100", "method": "bank", "allocations": [],
                                 "receipt_date": day})
    return {"PO receipt": (f"/purchase-orders/{pending['id']}/receive", receipt),
            "supplier bill": (f"/purchase-orders/{unbilled['id']}/bills", bill),
            "bill approval": (f"/purchase-orders/{to_approve['id']}/bills/{held['id']}/approve", {}),
            "supplier payment": (f"/purchase-orders/{received['id']}/payments", {"amount": "100"}),
            "production completion": (f"/production-orders/{released()}/complete", {}),
            "shipment": (f"/sales-orders/{sold()}/ship", {}),
            "invoice": (f"/sales-orders/{sold('ship')}/invoice", {}),
            "customer payment": (f"/sales-orders/{sold('ship', 'invoice')}/payments", {"amount": "100"}),
            "sales return": returned(False),
            "credit note": (f"/sales-orders/{so_back}/returns/{ret['id']}/credit-note", {}),
            "refund": (f"/receipts/{advance['id']}/refunds", {"amount": "40", "method": "bank", "reason": "advance back"}),
            "return to vendor": to_vendor(False),
            "debit note": to_vendor(True)}


def assert_shipments_match_postings():
    """Roadmap 1.3, in the test's database: every SO_SHIP stock movement and journal entry that is not a reversal is
    exactly one shipment's (a line's ledger_id, a shipment's entry_id, of the same order and company); a shipment is
    reversed exactly when its entry and movements are; and every order line's shipped_qty is what its posted shipments
    hold."""
    from app.core.db import engine
    q = lambda c, sql: c.execute(sa.text(sql)).all()
    with engine.connect() as c:
        assert q(c, """SELECT m.id FROM stock_ledger m WHERE m.ref_type = 'SO_SHIP' AND m.reverses_id IS NULL
                       AND (SELECT count(*) FROM shipment_lines l JOIN shipments s ON s.id = l.shipment_id
                            WHERE l.ledger_id = m.id AND s.so_id = m.ref_id AND s.tenant_id = m.tenant_id) != 1""") == []
        assert q(c, """SELECT e.id FROM journal_entries e WHERE e.ref_type = 'SO_SHIP' AND e.reverses_id IS NULL
                       AND (SELECT count(*) FROM shipments s WHERE s.entry_id = e.id AND s.so_id = e.ref_id
                            AND s.tenant_id = e.tenant_id) != 1""") == []
        assert q(c, """SELECT s.id FROM shipments s
                       WHERE (s.status = 'reversed') != EXISTS (SELECT 1 FROM journal_entries r WHERE r.reverses_id = s.entry_id)
                          OR EXISTS (SELECT 1 FROM shipment_lines l WHERE l.shipment_id = s.id AND (s.status = 'reversed')
                                     != EXISTS (SELECT 1 FROM stock_ledger r WHERE r.reverses_id = l.ledger_id))""") == []
        assert q(c, """SELECT l.id FROM so_lines l WHERE l.shipped_qty != coalesce((
                         SELECT sum(sl.qty) FROM shipment_lines sl JOIN shipments s ON s.id = sl.shipment_id
                         WHERE sl.so_line_id = l.id AND s.status = 'posted'), 0)""") == []


def assert_returns_match_postings():
    """Roadmap 1.7, in the test's database: every SO_RETURN stock movement and journal entry that is not a reversal is
    exactly one return's (a line's ledger_id, a return's entry_id, of the same order and company); a return is reversed
    exactly when its entry and movements are; every order line's returned_qty is what its posted returns hold; and no
    stock is reserved in a warehouse whose stock is not for sale."""
    from app.core.db import engine
    q = lambda c, sql: c.execute(sa.text(sql)).all()
    with engine.connect() as c:
        assert q(c, """SELECT m.id FROM stock_ledger m WHERE m.ref_type = 'SO_RETURN' AND m.reverses_id IS NULL
                       AND (SELECT count(*) FROM sales_return_lines l JOIN sales_returns r ON r.id = l.return_id
                            WHERE l.ledger_id = m.id AND r.so_id = m.ref_id AND r.tenant_id = m.tenant_id) != 1""") == []
        assert q(c, """SELECT e.id FROM journal_entries e WHERE e.ref_type = 'SO_RETURN' AND e.reverses_id IS NULL
                       AND (SELECT count(*) FROM sales_returns r WHERE r.entry_id = e.id AND r.so_id = e.ref_id
                            AND r.tenant_id = e.tenant_id) != 1""") == []
        assert q(c, """SELECT r.id FROM sales_returns r
                       WHERE (r.status = 'reversed') != EXISTS (SELECT 1 FROM journal_entries x WHERE x.reverses_id = r.entry_id)
                          OR EXISTS (SELECT 1 FROM sales_return_lines l WHERE l.return_id = r.id AND (r.status = 'reversed')
                                     != EXISTS (SELECT 1 FROM stock_ledger x WHERE x.reverses_id = l.ledger_id))
                          OR r.value != (SELECT sum(l.value) FROM sales_return_lines l WHERE l.return_id = r.id)""") == []
        assert q(c, """SELECT l.id FROM so_lines l WHERE l.returned_qty != coalesce((
                         SELECT sum(rl.qty) FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id
                         WHERE rl.so_line_id = l.id AND r.status = 'posted'), 0)""") == []
        assert q(c, """SELECT b.id FROM stock_balances b JOIN warehouses w ON w.id = b.warehouse_id
                       WHERE b.reserved > 0 AND NOT w.sellable""") == []


def assert_receipts_reconcile():
    """Roadmap 1.6, in the test's database: every invoice has its balance row at its total, allocated the sum of its
    allocations and credited that of its credit notes (1.7); a posted receipt's allocations add up to what it applies
    (amount - unallocated - refunded, refunded the sum of its refunds), a reversed one's to 0; every order's paid is
    what is allocated to its invoices and its credited the sum of its credit notes; and per company 1100 Receivables is
    what the invoices leave open and 2300 Customer Advances what the receipts leave unallocated. Amounts are compared
    rounded to 2 dp: exact numeric on PostgreSQL either way, but SQLite (the fast path) sums Numeric as floats."""
    from app.core.db import engine
    q = lambda c, sql: c.execute(sa.text(sql)).all()
    with engine.connect() as c:
        assert q(c, """SELECT i.id FROM invoices i LEFT JOIN invoice_balances b ON b.invoice_id = i.id
                       WHERE b.id IS NULL OR b.total <> i.total OR round(b.allocated, 2) <> round(coalesce((SELECT sum(a.amount)
                             FROM receipt_allocations a WHERE a.invoice_id = i.id), 0), 2)
                          OR round(b.credited, 2) <> round(coalesce((SELECT sum(n.total) FROM credit_notes n WHERE n.invoice_id = i.id), 0), 2)""") == []
        assert q(c, """SELECT r.id FROM customer_receipts r WHERE round(coalesce((SELECT sum(a.amount) FROM receipt_allocations a
                       WHERE a.receipt_id = r.id), 0), 2) <> round(CASE WHEN r.status = 'posted' THEN r.amount - r.unallocated
                       - r.refunded ELSE 0 END, 2)
                       OR round(r.refunded, 2) <> round(coalesce((SELECT sum(f.amount) FROM customer_refunds f WHERE f.receipt_id = r.id), 0), 2)""") == []
        assert q(c, """SELECT so.id FROM sales_orders so WHERE round(so.paid, 2) <> round(coalesce((SELECT sum(a.amount)
                       FROM receipt_allocations a JOIN invoices i ON i.id = a.invoice_id WHERE i.so_id = so.id), 0), 2)
                       OR round(so.credited, 2) <> round(coalesce((SELECT sum(n.total) FROM credit_notes n WHERE n.so_id = so.id), 0), 2)""") == []
        assert q(c, """SELECT t.id FROM tenants t
                       WHERE round(coalesce((SELECT sum(l.debit - l.credit) FROM journal_lines l JOIN accounts a ON a.id = l.account_id
                                       WHERE a.tenant_id = t.id AND a.code = '1100'), 0), 2)
                          <> round(coalesce((SELECT sum(b.total - b.allocated - b.credited) FROM invoice_balances b
                                       WHERE b.tenant_id = t.id), 0), 2)
                          OR round(coalesce((SELECT sum(l.credit - l.debit) FROM journal_lines l JOIN accounts a ON a.id = l.account_id
                                       WHERE a.tenant_id = t.id AND a.code = '2300'), 0), 2)
                          <> round(coalesce((SELECT sum(r.unallocated) FROM customer_receipts r WHERE r.tenant_id = t.id), 0), 2)""") == []


def assert_vendor_returns_reconcile():
    """Roadmap 1.9, in the test's database: every VENDOR_RETURN stock movement and journal entry that is not a reversal
    is exactly one return's (a line's ledger_id, a return's entry_id, of the same PO and company), every DEBIT_NOTE
    entry exactly one debit note's; a return is reversed exactly when its entry and movements are, never with a debit
    note; a return's value and GRNI value are its lines', a note's totals its lines' and its cost what its return's lines
    sent back billed; every PO line's returned_qty and debited_qty and every bill line's debited_qty are what posted
    returns and debit notes hold; every PO's debited is its notes' totals and its advanced what they took back from
    payments (1.10); and the supplier payments reconcile (assert_supplier_payments_reconcile). Amounts are compared
    rounded to 2 dp (SQLite sums Numeric as floats)."""
    from app.core.db import engine
    q = lambda c, sql: c.execute(sa.text(sql)).all()
    with engine.connect() as c:
        assert q(c, """SELECT m.id FROM stock_ledger m WHERE m.ref_type = 'VENDOR_RETURN' AND m.reverses_id IS NULL
                       AND (SELECT count(*) FROM vendor_return_lines l JOIN vendor_returns r ON r.id = l.return_id
                            WHERE l.ledger_id = m.id AND r.po_id = m.ref_id AND r.tenant_id = m.tenant_id) != 1""") == []
        assert q(c, """SELECT e.id FROM journal_entries e WHERE e.ref_type = 'VENDOR_RETURN' AND e.reverses_id IS NULL
                       AND (SELECT count(*) FROM vendor_returns r WHERE r.entry_id = e.id AND r.po_id = e.ref_id
                            AND r.tenant_id = e.tenant_id) != 1""") == []
        assert q(c, """SELECT e.id FROM journal_entries e WHERE e.ref_type = 'DEBIT_NOTE' AND (e.reverses_id IS NOT NULL
                       OR (SELECT count(*) FROM supplier_debit_notes n WHERE n.entry_id = e.id AND n.po_id = e.ref_id
                           AND n.tenant_id = e.tenant_id) != 1)""") == []
        assert q(c, """SELECT r.id FROM vendor_returns r
                       WHERE (r.status = 'reversed') != (r.entry_id IS NOT NULL AND EXISTS (SELECT 1 FROM journal_entries x
                                                          WHERE x.reverses_id = r.entry_id))
                          OR EXISTS (SELECT 1 FROM vendor_return_lines l WHERE l.return_id = r.id AND (r.status = 'reversed')
                                     != EXISTS (SELECT 1 FROM stock_ledger x WHERE x.reverses_id = l.ledger_id))
                          OR (r.status = 'reversed' AND EXISTS (SELECT 1 FROM supplier_debit_notes n WHERE n.return_id = r.id))
                          OR round(r.value, 2) <> round((SELECT sum(l.value) FROM vendor_return_lines l WHERE l.return_id = r.id), 2)
                          OR round(r.grni_value, 2) <> round((SELECT sum(l.grni_value) FROM vendor_return_lines l
                                                              WHERE l.return_id = r.id), 2)
                          OR (r.entry_id IS NULL) != NOT EXISTS (SELECT 1 FROM vendor_return_lines l
                                                                 WHERE l.return_id = r.id AND l.unbilled_qty > 0)""") == []
        assert q(c, """SELECT n.id FROM supplier_debit_notes n
                       WHERE round(n.total, 2) <> round((SELECT sum(l.value + l.cgst + l.sgst + l.igst)
                                                         FROM supplier_debit_note_lines l WHERE l.note_id = n.id), 2)
                          OR round(n.cost, 2) <> round((SELECT sum(l.cost) FROM supplier_debit_note_lines l WHERE l.note_id = n.id), 2)
                          OR round(n.cost, 2) <> round((SELECT sum(l.value - l.unbilled_value) FROM vendor_return_lines l
                                                        WHERE l.return_id = n.return_id), 2)""") == []
        assert q(c, """SELECT l.id FROM po_lines l
                       WHERE l.returned_qty != coalesce((SELECT sum(rl.qty) FROM vendor_return_lines rl
                             JOIN vendor_returns r ON r.id = rl.return_id WHERE rl.po_line_id = l.id AND r.status = 'posted'), 0)
                          OR l.debited_qty != coalesce((SELECT sum(nl.qty) FROM supplier_debit_note_lines nl
                                                        WHERE nl.po_line_id = l.id), 0)""") == []
        assert q(c, """SELECT b.id FROM supplier_bill_lines b WHERE b.debited_qty != coalesce((SELECT sum(nl.qty)
                       FROM supplier_debit_note_lines nl WHERE nl.bill_line_id = b.id), 0)""") == []
        assert q(c, """SELECT p.id FROM purchase_orders p
                       WHERE round(p.debited, 2) <> round(coalesce((SELECT sum(n.total) FROM supplier_debit_notes n
                                                                    WHERE n.po_id = p.id), 0), 2)
                          OR round(p.advanced, 2) <> round(coalesce((SELECT sum(n.advance_amount) FROM supplier_debit_notes n
                                                                     WHERE n.po_id = p.id), 0), 2)""") == []
    assert_supplier_payments_reconcile()


def assert_supplier_payments_reconcile():
    """Roadmap 1.10, in the test's database: every posted bill has its balance row at its value and a reversed one at
    0, a PO's receipts from before bills one at what they left billed; each balance's allocated is the sum of its
    allocations and its debited what debit note lines put on its bill; a posted payment's allocations add up to amount -
    unallocated, a reversed one's to 0; every VENDOR_PAYMENT entry that is not a reversal is a payment's, one of its
    allocations' or the correcting entry of a reversed one (same company); every PO's paid is what is allocated to its documents and its billed their totals; and
    per company 2000 Accounts Payable is what the documents leave open and 1500 Supplier Advances what the payments leave
    unallocated. Amounts are compared rounded to 2 dp (SQLite sums Numeric as floats)."""
    from app.core.db import engine
    q = lambda c, sql: c.execute(sa.text(sql)).all()
    with engine.connect() as c:
        assert q(c, """SELECT b.id FROM supplier_bills b LEFT JOIN bill_balances x ON x.bill_id = b.id
                       WHERE (b.status IN ('posted', 'reversed')) != (x.id IS NOT NULL)
                          OR round(x.total, 2) <> round(CASE WHEN b.status = 'posted' THEN b.value ELSE 0 END, 2)""") == []
        assert q(c, """SELECT x.id FROM bill_balances x
                       WHERE round(x.allocated, 2) <> round(coalesce((SELECT sum(a.amount) FROM supplier_payment_allocations a
                                                                     WHERE a.balance_id = x.id), 0), 2)
                          OR round(x.debited, 2) <> round(coalesce((SELECT sum(l.value + l.cgst + l.sgst + l.igst)
                                FROM supplier_debit_note_lines l WHERE l.bill_id = x.bill_id), 0), 2)
                          OR x.allocated + x.debited > x.total + 0.001""") == []
        assert q(c, """SELECT p.id FROM supplier_payments p
                       WHERE round(coalesce((SELECT sum(a.amount) FROM supplier_payment_allocations a WHERE a.payment_id = p.id), 0), 2)
                             <> round(CASE WHEN p.status = 'posted' THEN p.amount - p.unallocated ELSE 0 END, 2)""") == []
        assert q(c, """SELECT e.id FROM journal_entries e WHERE e.ref_type = 'VENDOR_PAYMENT' AND e.reverses_id IS NULL
                       AND NOT EXISTS (SELECT 1 FROM supplier_payments p WHERE p.id = e.ref_id AND p.tenant_id = e.tenant_id
                                       AND (p.entry_id = e.id OR p.status = 'reversed'
                                            OR EXISTS (SELECT 1 FROM supplier_payment_allocations a
                                                       WHERE a.payment_id = p.id AND a.entry_id = e.id)))""") == []
        assert q(c, """SELECT po.id FROM purchase_orders po
                       WHERE round(po.paid, 2) <> round(coalesce((SELECT sum(x.allocated) FROM bill_balances x
                                                                 WHERE x.po_id = po.id), 0), 2)
                          OR round(po.billed, 2) <> round(coalesce((SELECT sum(x.total) FROM bill_balances x
                                                                   WHERE x.po_id = po.id), 0), 2)""") == []
        balance = """round(coalesce((SELECT sum(l.debit - l.credit) FROM journal_lines l JOIN accounts a ON a.id = l.account_id
                     WHERE a.tenant_id = t.id AND a.code = '{code}'), 0), 2)"""
        assert q(c, f"""SELECT t.id FROM tenants t
                        WHERE {balance.format(code='1500')} <> round(coalesce((SELECT sum(p.unallocated)
                              FROM supplier_payments p WHERE p.tenant_id = t.id), 0), 2)
                           OR -{balance.format(code='2000')} <> round(coalesce((SELECT sum(x.total - x.allocated - x.debited)
                              FROM bill_balances x WHERE x.tenant_id = t.id), 0), 2)""") == []


def po(client, w, price="10", qty="2", h=None):
    r = client.post("/purchase-orders", headers=h or w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 201, r.text
    return r.json()


def user(client, w, email, role):
    assert client.post("/users", headers=w["h"], json={"email": email, "password": "supersecret1", "role": role}).status_code == 201
    return login(client, email)


def outbox(client, h, to=None):
    """Emails the outbox backend kept, newest first, read through GET /dev/outbox as an admin (h) of their company."""
    r = client.get("/dev/outbox", headers=h, params={"to": to} if to else None)
    assert r.status_code == 200, r.text
    return r.json()


def reset_token(client, h, email, newest=0):
    """The token in the newest reset email to email (newest=1: the one before), read from the outbox."""
    bodies = [e["body"] for e in outbox(client, h, email) if e["subject"] == "Reset your password"]
    return re.search(r"/app/#/reset-password\?token=([A-Za-z0-9_-]+)", bodies[newest]).group(1)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def running_api(env, log_path):
    """The real app under uvicorn (lifespan included) with env; yields its base URL once /health answers 200.
    Its output goes to log_path, not a pipe: nobody reads a pipe while the server runs, and a full one blocks it."""
    port = free_port()
    with open(log_path, "w") as log:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    base, deadline = f"http://127.0.0.1:{port}", time.monotonic() + 60
    try:
        while True:
            assert proc.poll() is None, f"the API exited with {proc.returncode}:\n" + log_path.read_text()[-2000:]
            try:
                with urllib.request.urlopen(base + "/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except OSError:  # not listening yet
                pass
            assert time.monotonic() < deadline, "the API did not answer /health in 60 s:\n" + log_path.read_text()[-2000:]
            time.sleep(0.3)
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def run_py(code, **env):
    """code in a fresh Python process; SECRET_KEY, ENV, DATABASE_URL and EMAIL_BACKEND only as given in env."""
    e = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "ENV", "DATABASE_URL", "EMAIL_BACKEND")}
    e.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=e, capture_output=True, text=True)


class Gate:
    """Test-only, in this test's own PostgreSQL database: every `event` (INSERT or UPDATE) on table waits at a gate (an
    advisory lock the test holds) until the test opens it, so a race happens the same way on every run, however loaded
    the machine is. wait_for(n) returns once n sessions of the database wait for a lock (at the gate, or for a row or
    advisory lock the code takes). A timer opens the gate after a minute, so a regression fails instead of hanging."""
    KEY = 7357  # advisory locks belong to one database: the test's own

    def __init__(self, table, event="INSERT"):
        assert event in ("INSERT", "UPDATE")
        self.engine = sa.create_engine(APP_DB_URL)
        with self.engine.begin() as c:
            c.execute(sa.text("CREATE FUNCTION test_gate() RETURNS trigger LANGUAGE plpgsql AS $$ "
                              f"BEGIN PERFORM pg_advisory_xact_lock_shared({self.KEY}); RETURN NEW; END $$"))
            c.execute(sa.text(f"CREATE TRIGGER test_gate BEFORE {event} ON {table} "
                              "FOR EACH ROW EXECUTE FUNCTION test_gate()"))
        self.lock = threading.Lock()
        self.conn = self.engine.raw_connection().driver_connection
        self.conn.autocommit = True
        self._sql("SELECT pg_advisory_lock(%s)", self.KEY)
        self.timer = threading.Timer(60, self.open)
        self.timer.daemon = True
        self.timer.start()

    def _sql(self, sql, *args):
        with self.conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()[0]

    def wait_for(self, n):
        deadline = time.monotonic() + 30
        while True:
            with self.lock:
                waiting = self._sql("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                    "AND wait_event_type = 'Lock'")
            if waiting >= n:
                return
            assert time.monotonic() < deadline, f"{waiting} of {n} sessions came to wait"
            time.sleep(0.02)

    def open(self):
        with self.lock:
            if self.conn is None:
                return
            self._sql("SELECT pg_advisory_unlock(%s)", self.KEY)
            self.conn.close()
            self.conn = None
        self.timer.cancel()
        self.engine.dispose()
