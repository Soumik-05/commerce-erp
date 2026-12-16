"""Requests creating the same thing at the same moment (R8): the first document number of a company, and users with
one email. Each used to check, find nothing and insert, so all but one hit the unique constraint: a 500. PostgreSQL
only (SQLite has one writer at a time). A test-only gate (tests.conftest.Gate) holds every request's insert until
all of them are there, so the race runs the same way on every run, however loaded the machine is."""
import threading

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from tests.conftest import ON_PG, Gate

pytestmark = pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")
TAKEN = "Email already registered"


def at_once(gate: Gate, sends: list) -> list:
    """Each send(client) in its own thread with its own client, released together once every one waits at the gate;
    their answers, in order. A 500 is an answer here, not an exception."""
    from app.main import app
    answers = [None] * len(sends)

    def run(i):
        answers[i] = sends[i](TestClient(app, raise_server_exceptions=False))
    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(sends))]
    for t in threads:
        t.start()
    gate.wait_for(len(sends))
    gate.open()
    for t in threads:
        t.join(60)
    return answers


def count(sql: str, **params) -> int:
    from app.core.db import SessionLocal
    with SessionLocal() as db:
        return db.execute(sa.text(sql), params).scalar()


def test_the_first_orders_of_a_company_placed_at_once_all_get_their_own_number(client, world):
    w = world
    body = {"vendor_id": w["vendor"], "lines": [{"item_id": w["steel"], "qty": "1", "unit_price": "10"}]}
    answers = at_once(Gate("doc_counters"), [lambda c: c.post("/purchase-orders", headers=w["h"], json=body)] * 4)
    assert [a.status_code for a in answers] == [201] * 4, [a.text for a in answers]
    assert sorted(a.json()["number"] for a in answers) == ["PO-00001", "PO-00002", "PO-00003", "PO-00004"]
    assert count("SELECT last FROM doc_counters WHERE prefix = 'PO'") == 4


def test_the_first_receipts_of_an_item_at_a_warehouse_at_once_all_post_into_one_balance(client, world):
    """The first stock row of an item at a warehouse (fixed with R7's single lock order: insert or nothing, then lock);
    the register's test for that half of R8."""
    w = world
    pos = []
    for _ in range(3):
        po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
            {"item_id": w["steel"], "qty": "5", "unit_price": "10"}]}).json()
        assert client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]).status_code == 200
        pos.append(po)
    receive = lambda po: lambda c: c.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": "5"}]})
    answers = at_once(Gate("stock_balances"), [receive(po) for po in pos])
    assert [a.status_code for a in answers] == [200] * 3, [a.text for a in answers]
    here = "FROM stock_balances WHERE item_id = :i AND warehouse_id = :w"
    assert count(f"SELECT count(*) {here}", i=w["steel"], w=w["wh"]) == 1
    assert count(f"SELECT qty {here}", i=w["steel"], w=w["wh"]) == 15
    assert client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_signups_with_one_email_at_the_same_moment_make_one_company(client):
    signup = lambda i: lambda c: c.post("/auth/register-tenant", json={
        "company": f"Race {i}", "email": "same@acme.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    answers = at_once(Gate("users"), [signup(i) for i in range(4)])
    assert sorted(a.status_code for a in answers) == [201, 409, 409, 409], [a.text for a in answers]
    assert [a.json() for a in answers if a.status_code == 409] == [{"detail": TAKEN}] * 3   # as the check answers
    assert count("SELECT count(*) FROM users WHERE email = 'same@acme.com'") == 1
    assert count("SELECT count(*) FROM tenants WHERE name LIKE 'Race %'") == 1              # the others rolled back


def test_a_user_added_while_another_request_invites_the_same_address_is_added_once(client, world):
    """Adding a user and inviting one both check the address under the company lock (adding since R8; before, the two
    deadlocked and one answered "please retry"), so they queue and the second finds it taken; a signup elsewhere holds
    no lock of this company, and the unique email stops it. Whichever loses answers 409 in its endpoint's usual shape."""
    w = world
    add = lambda c: c.post("/users", headers=w["h"], json={"email": "new@acme.com", "password": "supersecret1",
                                                            "role": "sales"})
    invite = lambda c: c.post("/users/invite", headers=w["h"], json={"email": "new@acme.com", "role": "sales"})
    added, invited = at_once(Gate("users"), [add, invite])
    assert sorted([added.status_code, invited.status_code]) == [201, 409], (added.text, invited.text)
    loser = added if added.status_code == 409 else invited
    assert loser.json() == ({"detail": TAKEN} if loser is added else {"error": TAKEN, "detail": None})
    assert count("SELECT count(*) FROM users WHERE email = 'new@acme.com'") == 1
