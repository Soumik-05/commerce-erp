"""A PO's buy-to-pay cycle (roadmap 0.2.8b): a read-only field on every PO answer, derived from its status, line
quantities and billed and paid amounts (no column), and a filter of the PO list. Billed means posted bills: a held
bill leaves the order where it was until it is approved."""
import pytest

from tests.conftest import signup

TODAY = "2026-12-13"          # the company's today in these tests (noon in India)
CYCLES = ["ordered", "approved", "partly_received", "received", "partly_billed", "billed", "partly_paid", "paid",
          "rejected", "cancelled"]


@pytest.fixture
def w(world, books_at):
    books_at("2026-12-13T06:30:00+00:00")
    return world


def order(client, w, qty="10", price="10"):
    r = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 201, r.text
    return r.json()


def post(client, w, po, path, body=None):
    r = client.post(f"/purchase-orders/{po['id']}{path}", headers=w["h"], json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


def receive(client, w, po, qty):
    return post(client, w, po, "/receive", {"warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": qty}]})


def bill(client, w, po, qty, price="10", ref="INV-1"):
    return post(client, w, po, "/bills", {"vendor_ref": ref, "bill_date": TODAY,
                                          "lines": [{"line_id": po["lines"][0]["id"], "qty": qty, "unit_price": price}]})


def cycle(client, w, po):
    return client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()["cycle"]


def listed(client, w, which):
    r = client.get(f"/purchase-orders?cycle={which}", headers=w["h"])
    assert r.status_code == 200, r.text
    return {p["id"] for p in r.json()}


def test_an_order_goes_through_its_whole_cycle_and_each_answer_says_where_it_is(client, w):
    po = order(client, w)
    assert po["cycle"] == "ordered"                                   # the create answer, not a stale value
    seen = [("ordered", po["cycle"])]
    seen.append(("approved", post(client, w, po, "/approve")["cycle"]))
    seen.append(("partly_received", receive(client, w, po, "4")["cycle"]))
    seen.append(("received", receive(client, w, po, "6")["cycle"]))
    bill(client, w, po, "4", ref="A")
    seen.append(("partly_billed", cycle(client, w, po)))
    bill(client, w, po, "6", ref="B")
    seen.append(("billed", cycle(client, w, po)))
    seen.append(("partly_paid", post(client, w, po, "/payments", {"amount": "30"})["cycle"]))
    seen.append(("paid", post(client, w, po, "/payments", {"amount": "70"})["cycle"]))
    assert [want for want, _ in seen] == [got for _, got in seen]
    assert listed(client, w, "paid") == {po["id"]}
    assert all(listed(client, w, c) == set() for c in CYCLES if c != "paid")


def test_partly_received_goods_billed_and_paid_are_partly_paid_not_paid(client, w):
    """Paid means the whole order: everything received, billed and paid."""
    po = order(client, w)
    post(client, w, po, "/approve")
    receive(client, w, po, "4")
    bill(client, w, po, "4")
    assert cycle(client, w, po) == "partly_billed"                     # 6 still to come
    assert post(client, w, po, "/payments", {"amount": "40"})["cycle"] == "partly_paid"
    assert receive(client, w, po, "6")["cycle"] == "partly_paid"


def test_a_held_bill_is_not_billed_until_it_is_approved(client, w):
    po = order(client, w)
    post(client, w, po, "/approve")
    receive(client, w, po, "10")
    held = bill(client, w, po, "6", price="20", ref="A")               # twice the PO price: held for approval
    assert held["status"] == "held"
    assert cycle(client, w, po) == "received"
    assert bill(client, w, po, "4", ref="B")["status"] == "posted"
    assert cycle(client, w, po) == "partly_billed"                     # the held 6 are not billed yet
    assert post(client, w, po, f"/bills/{held['id']}/approve")["status"] == "posted"   # an admin may approve their own
    assert cycle(client, w, po) == "billed"


def test_reversals_take_the_order_back_a_step_at_a_time(client, w):
    po = order(client, w)
    post(client, w, po, "/approve")
    receive(client, w, po, "10")
    b = bill(client, w, po, "10")
    post(client, w, po, "/payments", {"amount": "100"})
    reason = {"reason": "entered by mistake"}
    [p] = client.get(f"/purchase-orders/{po['id']}/payments", headers=w["h"]).json()
    assert post(client, w, po, f"/payments/{p['id']}/reverse", reason)["cycle"] == "billed"
    post(client, w, po, f"/bills/{b['id']}/reverse", reason)
    assert cycle(client, w, po) == "received"
    [g] = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    assert post(client, w, po, f"/receipts/{g['id']}/reverse", reason)["cycle"] == "approved"


def test_the_list_filters_on_the_cycle_exactly_as_the_field_says(client, w):
    made = {}
    made["ordered"] = order(client, w)
    made["rejected"] = order(client, w)
    post(client, w, made["rejected"], "/reject", {"reason": "not needed"})
    made["cancelled"] = order(client, w)
    post(client, w, made["cancelled"], "/cancel", {"reason": "ordered twice"})
    for name, qty_in, billed, paid in [("approved", None, None, None), ("partly_received", "5", None, None),
                                       ("received", "10", None, None), ("partly_billed", "10", "5", None),
                                       ("billed", "10", "10", None), ("partly_paid", "10", "10", "1"),
                                       ("paid", "10", "10", "100")]:
        po = made[name] = order(client, w)
        post(client, w, po, "/approve")
        if qty_in:
            receive(client, w, po, qty_in)
        if billed:
            bill(client, w, po, billed, ref=f"INV-{name}")
        if paid:
            post(client, w, po, "/payments", {"amount": paid})
    everything = client.get("/purchase-orders", headers=w["h"]).json()
    assert {p["id"]: p["cycle"] for p in everything} == {po["id"]: name for name, po in made.items()}
    for name, po in made.items():
        assert listed(client, w, name) == {po["id"]}, name
        assert client.get(f"/purchase-orders/{po['id']}", headers=w["h"]).json()["cycle"] == name
    both = client.get("/purchase-orders?cycle=received&status=received", headers=w["h"]).json()
    assert [p["id"] for p in both] == [made["received"]["id"]]          # with the status filter: both apply
    assert client.get("/purchase-orders?cycle=received&status=draft", headers=w["h"]).json() == []


def test_the_cycle_filter_takes_only_known_cycles_and_only_ones_own_company(client, w):
    po = order(client, w)
    assert client.get("/purchase-orders?cycle=shipped", headers=w["h"]).status_code == 422
    assert client.get("/purchase-orders?cycle=", headers=w["h"]).status_code == 422
    other = signup(client, "Other Co", "boss@other.com")
    assert client.get("/purchase-orders?cycle=ordered", headers=other).json() == []
    assert listed(client, w, "ordered") == {po["id"]}
