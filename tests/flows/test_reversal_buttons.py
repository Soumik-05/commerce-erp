"""Reversals in the screens (roadmap 1.11): each reversible document's answer says whether the user reading it may
reverse it (can_reverse; an allocation can_take_off; a sales order can_cancel), from the same rules the reversal
applies: posting.reverse, the document's own state, and never one's own posting unless an admin. The screens show a
button only when it is true; the endpoints still check everything, and a true answer's reversal goes through."""
import sqlalchemy as sa

from tests.conftest import bill_received, make_widgets, stock_up, user

REASON = {"reason": "posted by mistake"}


def become(email, role):
    """Changes a user's role straight in the database, so the author of a posting may also reverse postings."""
    from app.core.db import engine
    with engine.begin() as c:
        c.execute(sa.text("UPDATE users SET role = :r WHERE email = :e"), {"r": role, "e": email})


def people(client, w) -> dict:
    """The company's admin, two accountants, a sales user, a purchaser and a storekeeper."""
    return {"admin": w["h"], "acct": user(client, w, "acct@acme.com", "accountant"),
            "acct2": user(client, w, "acct2@acme.com", "accountant"), "sales": user(client, w, "sales@acme.com", "sales"),
            "buyer": user(client, w, "buyer@acme.com", "purchaser"), "store": user(client, w, "store@acme.com", "warehouse")}


def flags(client, who: dict, read, field="can_reverse") -> dict:
    """{person: the field, as each of them reads the document; None for one who may not read it (403)}."""
    def one(h):
        try:
            return read(h)[field]
        except (KeyError, TypeError):      # a 403's {"detail": ...}, or a list's 403 indexed
            return None
    return {name: one(h) for name, h in who.items()}


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def approved_po(client, w, qty="10"):
    po = ok(client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": qty, "unit_price": "10"}]}), 201)
    ok(client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"]))
    return po


def receive(client, w, po, h):
    return ok(client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={
        "warehouse_id": w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]}))


def test_a_goods_receipt_says_who_may_reverse_it_and_that_is_what_the_reversal_does(client, world):
    w = world
    who = people(client, w)
    po = approved_po(client, w)
    receive(client, w, po, who["store"])                         # the storekeeper's posting
    become("store@acme.com", "accountant")                       # now they may reverse postings, not their own
    read = lambda h: client.get(f"/purchase-orders/{po['id']}/receipts", headers=h).json()[0]
    assert flags(client, who, read) == {"admin": True, "acct": True, "acct2": True, "sales": None, "buyer": False,
                                        "store": False}
    rid = read(w["h"])["id"]
    path = f"/purchase-orders/{po['id']}/receipts/{rid}/reverse"
    assert client.post(path, headers=who["store"], json=REASON).status_code == 403     # false: refused
    assert client.post(path, headers=who["sales"], json=REASON).status_code == 403
    ok(client.post(path, headers=who["acct"], json=REASON))                            # true: goes through
    assert set(flags(client, who, read).values()) == {False, None}                     # reversed: nobody


def test_a_supplier_bill_counts_its_author_and_approver_and_stands_once_debited(client, world):
    w = world
    who = people(client, w)
    po = approved_po(client, w)
    receive(client, w, po, w["h"])
    bill = bill_received(client, w, po["id"], h=who["acct"])     # the accountant's bill
    read = lambda h: client.get(f"/purchase-orders/{po['id']}/bills", headers=h).json()[0]
    assert flags(client, who, read) == {"admin": True, "acct": False, "acct2": True, "sales": None, "buyer": False,
                                        "store": False}
    assert client.post(f"/purchase-orders/{po['id']}/bills/{bill['id']}/reverse", headers=who["acct"],
                       json=REASON).status_code == 403
    [g] = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    ok(client.post(f"/purchase-orders/{po['id']}/returns", headers=who["buyer"], json={
        "lines": [{"receipt_line_id": g["lines"][0]["id"], "qty": "1"}], "reason": "wrong grade"}), 201)
    assert set(flags(client, who, read).values()) == {False, None}     # a debit note on it: the bill stands
    assert client.post(f"/purchase-orders/{po['id']}/bills/{bill['id']}/reverse", headers=who["acct2"],
                       json=REASON).status_code == 409


def test_a_return_to_vendor_without_a_debit_note_says_who_may_reverse_it(client, world):
    w = world
    who = people(client, w)
    po = approved_po(client, w)
    receive(client, w, po, w["h"])
    [g] = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()
    ok(client.post(f"/purchase-orders/{po['id']}/returns", headers=who["buyer"], json={
        "lines": [{"receipt_line_id": g["lines"][0]["id"], "qty": "1"}], "reason": "wrong grade"}), 201)
    become("buyer@acme.com", "accountant")
    read = lambda h: client.get(f"/purchase-orders/{po['id']}/returns", headers=h).json()[0]
    assert flags(client, who, read) == {"admin": True, "acct": True, "acct2": True, "sales": None, "buyer": False,
                                        "store": False}
    rid = read(w["h"])["id"]
    assert client.get(f"/vendor-returns/{rid}", headers=who["acct"]).json()["can_reverse"] is True
    assert client.post(f"/purchase-orders/{po['id']}/returns/{rid}/reverse", headers=who["buyer"],
                       json=REASON).status_code == 403
    ok(client.post(f"/purchase-orders/{po['id']}/returns/{rid}/reverse", headers=who["acct2"], json=REASON))
    assert set(flags(client, who, read).values()) == {False, None}


def test_a_supplier_payment_and_its_allocations_say_who_may_reverse_or_take_them_off(client, world):
    w = world
    who = people(client, w)
    po = approved_po(client, w)
    receive(client, w, po, w["h"])
    bill_received(client, w, po["id"])
    pv = ok(client.post("/supplier-payments", headers=who["acct"], json={
        "vendor_id": w["vendor"], "amount": "150", "method": "bank"}), 201)       # 100 on the bill, 50 advance
    path = f"/supplier-payments/{pv['id']}"
    read = lambda h: client.get(path, headers=h).json()
    take_off = lambda h: read(h)["allocations"][0]
    assert {k: v for k, v in flags(client, who, read).items() if k in ("admin", "acct", "acct2")} == \
        {"admin": True, "acct": False, "acct2": True}
    assert flags(client, {k: who[k] for k in ("admin", "acct", "acct2")}, take_off, "can_take_off") == \
        {"admin": True, "acct": False, "acct2": True}
    assert client.get("/supplier-payments", headers=who["acct2"]).json()[0]["can_reverse"] is True
    aid = take_off(w["h"])["id"]
    assert client.post(f"{path}/allocations/{aid}/reverse", headers=who["acct"], json=REASON).status_code == 403
    ok(client.post(f"{path}/allocations/{aid}/reverse", headers=who["acct2"], json=REASON))
    assert take_off(w["h"])["can_take_off"] is False                               # taken off: no longer stands
    ok(client.post(f"{path}/reverse", headers=who["acct2"], json=REASON))
    after = read(w["h"])
    assert after["can_reverse"] is False and not any(a["can_take_off"] for a in after["allocations"])


def sold_and_shipped(client, w, h_sales, invoice=False):
    so = ok(client.post("/sales-orders", headers=h_sales, json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                        "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}), 201)
    ok(client.post(f"/sales-orders/{so['id']}/confirm", headers=h_sales))
    ok(client.post(f"/sales-orders/{so['id']}/ship", headers=h_sales, json={}))
    if invoice:
        ok(client.post(f"/sales-orders/{so['id']}/invoice", headers=h_sales, json={}))
    return so


def test_a_shipment_says_who_may_reverse_it_until_it_is_invoiced(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w)
    who = people(client, w)
    so = sold_and_shipped(client, w, who["sales"])
    become("sales@acme.com", "accountant")
    read = lambda h: client.get(f"/sales-orders/{so['id']}/shipments", headers=h).json()[0]
    assert flags(client, who, read) == {"admin": True, "acct": True, "acct2": True, "sales": False, "buyer": None,
                                        "store": None}
    sid = read(w["h"])["id"]
    assert client.post(f"/sales-orders/{so['id']}/shipments/{sid}/reverse", headers=who["sales"],
                       json=REASON).status_code == 403
    ok(client.post(f"/sales-orders/{so['id']}/shipments/{sid}/reverse", headers=who["acct"], json=REASON))
    assert set(flags(client, who, read).values()) == {False, None}
    become("sales@acme.com", "sales")
    invoiced = sold_and_shipped(client, w, who["sales"], invoice=True)
    [s] = client.get(f"/sales-orders/{invoiced['id']}/shipments", headers=who["acct"]).json()
    assert s["can_reverse"] is False                      # invoiced: its goods come back by a return
    assert client.post(f"/sales-orders/{invoiced['id']}/shipments/{s['id']}/reverse", headers=who["acct"],
                       json=REASON).status_code == 409


def test_a_sales_return_and_a_customer_receipt_say_who_may_reverse_them(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w)
    who = people(client, w)
    so = sold_and_shipped(client, w, who["sales"], invoice=True)
    [s] = client.get(f"/sales-orders/{so['id']}/shipments", headers=w["h"]).json()
    ret = ok(client.post(f"/sales-orders/{so['id']}/shipments/{s['id']}/returns", headers=who["sales"], json={
        "lines": [{"line_id": s["lines"][0]["id"], "qty": "1"}], "reason": "damaged in transit"}), 201)
    rc = ok(client.post("/receipts", headers=who["acct"], json={"customer_id": w["cust"], "amount": "100",
                                                                 "method": "bank"}), 201)
    become("sales@acme.com", "accountant")
    returns = lambda h: client.get(f"/sales-orders/{so['id']}/returns", headers=h).json()[0]
    assert flags(client, who, returns) == {"admin": True, "acct": True, "acct2": True, "sales": False,
                                           "buyer": None, "store": None}
    assert client.get(f"/sales-returns/{ret['id']}", headers=who["acct"]).json()["can_reverse"] is True
    receipt = lambda h: client.get(f"/receipts/{rc['id']}", headers=h).json()
    alloc = lambda h: receipt(h)["allocations"][0]
    three = {k: who[k] for k in ("admin", "acct", "acct2")}
    assert flags(client, three, receipt) == {"admin": True, "acct": False, "acct2": True}
    assert flags(client, three, alloc, "can_take_off") == {"admin": True, "acct": False, "acct2": True}
    assert client.get("/receipts", headers=who["acct2"]).json()[0]["can_reverse"] is True
    ok(client.post(f"/sales-orders/{so['id']}/returns/{ret['id']}/reverse", headers=who["acct"], json=REASON))
    assert returns(w["h"])["can_reverse"] is False
    assert client.post(f"/receipts/{rc['id']}/reverse", headers=who["acct"], json=REASON).status_code == 403
    ok(client.post(f"/receipts/{rc['id']}/reverse", headers=who["acct2"], json=REASON))
    assert receipt(w["h"])["can_reverse"] is False and alloc(w["h"])["can_take_off"] is False


def test_a_production_completion_says_who_may_reverse_it(client, world):
    w = world
    stock_up(client, w)
    who = people(client, w)
    mo = ok(client.post("/production-orders", headers=who["store"], json={"item_id": w["widget"], "warehouse_id": w["wh"],
                                                                          "qty": "2"}), 201)
    ok(client.post(f"/production-orders/{mo['id']}/release", headers=who["store"]))
    ok(client.post(f"/production-orders/{mo['id']}/complete", headers=who["store"]))
    become("store@acme.com", "accountant")
    read = lambda h: client.get(f"/production-orders/{mo['id']}", headers=h).json()
    listed = lambda h: next(o for o in client.get("/production-orders", headers=h).json() if o["id"] == mo["id"])
    readers = {k: who[k] for k in ("admin", "acct", "acct2", "store")}   # sales and purchasing do not read them
    expected = {"admin": True, "acct": True, "acct2": True, "store": False}
    assert flags(client, readers, read) == expected == flags(client, readers, listed)
    path = f"/production-orders/{mo['id']}/completion/reverse"
    assert client.post(path, headers=who["store"], json=REASON).status_code == 403
    ok(client.post(path, headers=who["acct"], json=REASON))
    assert read(w["h"])["can_reverse"] is False                   # released again: nothing to reverse


def test_a_sales_order_says_who_may_cancel_it_while_it_can_be(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w)
    who = people(client, w)
    so = ok(client.post("/sales-orders", headers=who["sales"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                        "lines": [{"item_id": w["widget"], "qty": "2", "unit_price": "500"}]}), 201)
    read = lambda h: client.get(f"/sales-orders/{so['id']}", headers=h).json()
    assert flags(client, who, read, "can_cancel") == {"admin": True, "acct": False, "acct2": False, "sales": True,
                                                      "buyer": None, "store": None}
    ok(client.post(f"/sales-orders/{so['id']}/confirm", headers=who["sales"]))
    ok(client.post(f"/sales-orders/{so['id']}/ship", headers=who["sales"], json={}))
    assert read(who["sales"])["can_cancel"] is False              # shipped whole: its goods come back by a return
    assert client.post(f"/sales-orders/{so['id']}/cancel", headers=who["sales"], json=REASON).status_code == 409
