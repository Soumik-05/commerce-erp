import os
import tempfile

os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ.setdefault("ENV", "dev")
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-32+chars"

import pytest
from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app


@pytest.fixture
def client():
    from app.ratelimit import limiter
    limiter.reset()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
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
