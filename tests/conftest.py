"""Test database: on PostgreSQL every test gets a fresh database cloned from a template built by
`alembic upgrade head`, so tests run on the real schema with every trigger, constraint and alembic_version.
Rows are never deleted to reset state (the append-only triggers forbid it): each test's database is dropped.
Without TEST_DATABASE_URL the suite runs on SQLite (create_all, no triggers) for quick local runs only."""
import itertools
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
TEST_URL = os.getenv("TEST_DATABASE_URL") or ""
ON_PG = TEST_URL.startswith("postgresql")

# Every PostgreSQL database a run creates is named erp_pytest_<run id>_<purpose>. The run holds a session advisory
# lock on its id while it lives, so a later run can tell a crashed run's leftovers (lock free) from a live run's.
DB_PREFIX = "erp_pytest_"
RUN_ID = f"{secrets.randbelow(2**31):08x}"     # < 2**31: fits the int4 key of pg_advisory_lock(int, int)
LOCK_CLASS = 0x45525054                         # "ERPT": first key of the advisory lock, namespaces our locks
_OUR_DB = re.compile(rf"{DB_PREFIX}([0-9a-f]{{8}})_[a-z0-9_]+")
TEMPLATE_DB, WORK_DB = f"{DB_PREFIX}{RUN_ID}_template", f"{DB_PREFIX}{RUN_ID}_work"
_scratch_numbers = itertools.count(1)


def pg_url(database: str) -> str:
    return make_url(TEST_URL).set(database=database).render_as_string(hide_password=False)


def scratch_db_name() -> str:
    """A unique name for a database a test creates itself (needs the pg_admin fixture, which holds the run lock)."""
    return f"{DB_PREFIX}{RUN_ID}_scratch{next(_scratch_numbers)}"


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
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-32+chars"
APP_DB_URL = os.environ["DATABASE_URL"]

import pytest
from fastapi.testclient import TestClient

from app.core.db import Base, engine
from app.main import app


def _drop_crashed_runs_databases(admin):
    """Drops databases left by runs that died (only names of our exact pattern, only when their run's lock is free)."""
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
    admin.execute(sa.text("SELECT pg_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": int(RUN_ID, 16)})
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


@pytest.fixture
def client(fresh_db):
    from app.core.ratelimit import limiter
    limiter.reset()
    with TestClient(app) as c:
        yield c


def signup(client, company="Acme Mfg", email="admin@acme.com"):
    r = client.post("/auth/register-tenant", json={"company": company, "email": email, "password": "supersecret1"})
    assert r.status_code == 201, r.text
    return login(client, email)


def login(client, email, password="supersecret1"):
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def world(client):
    """A tenant with a raw item, a finished item + BOM, vendor, customer, warehouse."""
    h = signup(client)
    mk = lambda path, body: client.post(path, json=body, headers=h).json()["id"]
    steel = mk("/items", {"sku": "STEEL", "name": "Steel rod", "kind": "raw", "reorder_level": "50"})
    bolt = mk("/items", {"sku": "BOLT", "name": "Bolt", "kind": "raw"})
    widget = mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "finished", "sale_price": "500"})
    wh = mk("/warehouses", {"code": "MAIN", "name": "Main"})
    vendor = mk("/partners", {"kind": "vendor", "name": "SteelCo"})
    cust = mk("/partners", {"kind": "customer", "name": "BuyerCo"})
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


# ---- helpers used by several test files
def make_widgets(client, w, qty="10"):
    mo = client.post("/production-orders", headers=w["h"], json={"item_id": w["widget"], "warehouse_id": w["wh"], "qty": qty}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=w["h"]).status_code == 200
    return mo, client.post(f"/production-orders/{mo['id']}/complete", headers=w["h"])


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


def run_py(code, **env):
    """code in a fresh Python process; SECRET_KEY, ENV, DATABASE_URL and EMAIL_BACKEND only as given in env."""
    e = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "ENV", "DATABASE_URL", "EMAIL_BACKEND")}
    e.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=e, capture_output=True, text=True)
