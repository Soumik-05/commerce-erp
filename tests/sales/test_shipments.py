"""Shipment documents (roadmap 1.3): every shipment of a sales order is a numbered document, its lines pointing at the
stock movements that issued them and itself at its cost-of-goods-sold entry, so one shipment can be reversed exactly.
Numbers run per company and financial year (April to March): SH-2026-27-00001."""
import re
from decimal import Decimal

import pytest
import sqlalchemy as sa

from tests.conftest import assert_shipments_match_postings, make_widgets, posting_counts, signup, stock_up, user

REASON = {"reason": "posted by mistake"}


def shop(client, w, widgets="10"):
    stock_up(client, w)
    assert make_widgets(client, w, widgets)[1].status_code == 200


def sold(client, w, qty="4", h=None, **extra) -> int:
    """A confirmed order of qty widgets at 50 (and of extra {item: qty} at 5), from the world's warehouse."""
    lines = [{"item_id": w["widget"], "qty": qty, "unit_price": "50"}] + \
            [{"item_id": w[item], "qty": q, "unit_price": "5"} for item, q in extra.items()]
    so = client.post("/sales-orders", headers=h or w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": lines}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=h or w["h"]).status_code == 200
    return so["id"]


def shipped_qty(so_id) -> dict[int, Decimal]:
    from app.core.db import engine
    with engine.connect() as c:
        return dict(c.execute(sa.text("SELECT id, shipped_qty FROM so_lines WHERE so_id = :s"), {"s": so_id}).all())


def postings(so_id) -> tuple[list, list]:
    """The order's SO_SHIP stock movements (id, item, qty, value) and entries (id, COGS debit) that are not reversals."""
    from app.core.db import engine
    with engine.connect() as c:
        moves = c.execute(sa.text("SELECT id, item_id, qty_delta, value_delta FROM stock_ledger WHERE ref_type = 'SO_SHIP' "
                                  "AND ref_id = :s AND reverses_id IS NULL ORDER BY id"), {"s": so_id}).all()
        entries = c.execute(sa.text(
            "SELECT e.id, coalesce(sum(l.debit), 0) FROM journal_entries e LEFT JOIN journal_lines l ON l.entry_id = e.id "
            "AND l.debit > 0 WHERE e.ref_type = 'SO_SHIP' AND e.ref_id = :s AND e.reverses_id IS NULL "
            "GROUP BY e.id ORDER BY e.id"), {"s": so_id}).all()
    return moves, entries


def test_shipping_an_order_records_a_numbered_shipment_pointing_at_its_postings(client, world, books_at):
    w = world
    books_at("2026-12-16T06:00:00+00:00")
    shop(client, w)
    so = sold(client, w, "4", bolt="10")
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    moves, [(entry_id, cogs)] = postings(so)
    me = client.get("/me", headers=w["h"]).json()["id"]
    assert (s["number"], s["so_id"], s["warehouse_id"], s["posting_date"], s["status"], s["created_by"]) == \
           ("SH-2026-27-00001", so, w["wh"], "2026-12-16", "posted", me)
    assert Decimal(s["value"]) == cogs > 0
    lines = {l["item_id"]: l for l in s["lines"]}
    assert {i: (Decimal(l["qty"]), Decimal(l["value"])) for i, l in lines.items()} == \
           {m.item_id: (-m.qty_delta, -m.value_delta) for m in moves}
    assert sum(Decimal(l["value"]) for l in s["lines"]) == cogs
    order = client.get(f"/sales-orders/{so}", headers=w["h"]).json()
    assert set(shipped_qty(so).values()) == {Decimal("4"), Decimal("10")}
    assert order["status"] == "shipped"
    assert_shipments_match_postings()
    from app.core.db import engine
    with engine.connect() as c:   # the document points at exactly those postings
        assert c.execute(sa.text("SELECT entry_id FROM shipments WHERE id = :s"), {"s": s["id"]}).scalar() == entry_id
        assert {r[0] for r in c.execute(sa.text("SELECT ledger_id FROM shipment_lines WHERE shipment_id = :s"),
                                        {"s": s["id"]})} == {m.id for m in moves}


def test_reversing_marks_the_shipment_reversed_and_the_next_one_takes_the_next_number(client, world, books_at):
    w = world
    books_at("2026-12-16T06:00:00+00:00")
    shop(client, w)
    so = sold(client, w)
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert set(shipped_qty(so).values()) == {Decimal("0")}
    assert_shipments_match_postings()
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    got = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    assert [(s["number"], s["status"]) for s in got] == [("SH-2026-27-00001", "reversed"), ("SH-2026-27-00002", "posted")]
    assert got[0]["value"] == got[1]["value"]          # the average cost was restored by the reversal
    assert set(shipped_qty(so).values()) == {Decimal("4")}
    assert_shipments_match_postings()
    audit = client.get("/reports/audit", headers=w["h"], params={"limit": 50}).json()
    reversal = next(a for a in audit if a["action"] == "reverse_shipment")
    assert (reversal["detail"]["shipment_id"], reversal["detail"]["number"]) == (got[0]["id"], "SH-2026-27-00001")


def test_shipment_numbers_run_per_company_and_financial_year_without_gaps(client, world, books_at):
    w = world
    books_at("2027-03-31T06:00:00+00:00")       # the last day of financial year 2026-27 in India
    shop(client, w)
    first, refused, second = sold(client, w, "1"), sold(client, w, "1"), sold(client, w, "1")
    assert client.post(f"/sales-orders/{first}/ship", headers=w["h"]).status_code == 200
    r = client.post(f"/sales-orders/{refused}/ship", headers=w["h"], json={"posting_date": "2027-04-01"})
    assert r.status_code == 422                   # in the future: refused, and no number used
    assert client.post(f"/sales-orders/{second}/ship", headers=w["h"]).status_code == 200
    books_at("2027-04-01T06:00:00+00:00")       # a new financial year: a new series
    late = sold(client, w, "1")                  # posted on the old year's last day: the old year's series
    assert client.post(f"/sales-orders/{late}/ship", headers=w["h"], json={"posting_date": "2027-03-31"}).status_code == 200
    assert client.post(f"/sales-orders/{refused}/ship", headers=w["h"]).status_code == 200
    number = lambda so: client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()[0]["number"]
    assert [number(so) for so in (first, second, refused, late)] == \
           ["SH-2026-27-00001", "SH-2026-27-00002", "SH-2027-28-00001", "SH-2026-27-00003"]
    other = signup(client, "Other Co", "boss@other.com")   # another company: its own series
    mk = lambda path, body: client.post(path, json=body, headers=other).json()["id"]
    o = {"h": other, "steel": mk("/items", {"sku": "STEEL", "name": "Steel", "kind": "raw", "gst_rate": "18"}),
         "bolt": mk("/items", {"sku": "BOLT", "name": "Bolt", "kind": "raw", "gst_rate": "18"}),
         "widget": mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "finished", "gst_rate": "18"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "V", "state_code": "27"}),
         "cust": mk("/partners", {"kind": "customer", "name": "C", "state_code": "27"})}
    mk("/boms", {"item_id": o["widget"], "output_qty": "1", "lines": [{"component_id": o["steel"], "qty": "2"}]})
    shop(client, o, "1")
    theirs = sold(client, o, "1")
    assert client.post(f"/sales-orders/{theirs}/ship", headers=other).status_code == 200
    assert client.get(f"/sales-orders/{theirs}/shipments", headers=other).json()[0]["number"] == "SH-2027-28-00001"


def test_shipments_are_read_by_sales_of_their_own_company(client, world):
    w = world
    shop(client, w)
    so = sold(client, w)
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    other = signup(client, "Other Co", "boss@other.com")
    assert client.get(f"/sales-orders/{so}/shipments", headers=other).status_code == 404
    assert client.get(f"/sales-orders/{so}/shipments").status_code == 401


# ---- partial shipments (roadmap 1.3): POST /sales-orders/{id}/shipments with lines
def lines_of(client, w, so) -> dict[int, dict]:
    """{item_id: line} of the order, with id, shipped_qty and to_ship."""
    return {l["item_id"]: l for l in client.get(f"/sales-orders/{so}", headers=w["h"]).json()["lines"]}


def ship_lines(client, w, so, qtys: dict[str, str], h=None, key=None, **extra):
    line = {i: l["id"] for i, l in lines_of(client, w, so).items()}
    headers = {**(h or w["h"]), **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/sales-orders/{so}/shipments", headers=headers, json={
        "lines": [{"line_id": line[w[i]], "qty": q} for i, q in qtys.items()], **extra})


def test_a_shipment_ships_part_of_an_order_and_the_rest_later(client, world):
    w = world
    shop(client, w)
    so = sold(client, w, "4", bolt="10")
    r = ship_lines(client, w, so, {"widget": "1", "bolt": "10"})
    assert r.status_code == 201, r.text
    got = r.json()
    assert re.fullmatch(r"SH-\d{4}-\d{2}-00001", got["number"]), got["number"]
    assert (got["so_id"], got["warehouse_id"], got["status"]) == (so, w["wh"], "posted")
    assert sorted((l["item_id"], l["qty"]) for l in got["lines"]) == sorted([(w["widget"], "1.0000"), (w["bolt"], "10.0000")])
    assert got["order"]["status"] == "partially_shipped"
    assert {l["item_id"]: (l["shipped_qty"], l["to_ship"]) for l in got["order"]["lines"]} == {
        w["widget"]: ("1.0000", "3.0000"), w["bolt"]: ("10.0000", "0.0000")}
    r = ship_lines(client, w, so, {"widget": "2"})
    assert r.status_code == 201 and r.json()["order"]["status"] == "partially_shipped"
    r = client.post(f"/sales-orders/{so}/ship", headers=w["h"])        # the old call ships what is left
    assert r.status_code == 200 and r.json()["status"] == "shipped", r.text
    shipments = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    assert [[(l["item_id"], l["qty"]) for l in s["lines"]] for s in shipments][1:] == [
        [(w["widget"], "2.0000")], [(w["widget"], "1.0000")]]
    row = {r["sku"]: r for r in client.get("/reports/stock", headers=w["h"]).json()}
    assert (row["WIDGET"]["qty"], row["WIDGET"]["reserved"]) == ("6.0000", "0.0000")
    assert_shipments_match_postings()


@pytest.mark.parametrize("qtys, code, error", [
    ({"widget": "5"}, 409, "Shipment exceeds the quantity left to ship"),
    ({"widget": "0"}, 422, None),
    ({"widget": "-1"}, 422, None),
    ({"widget": "1.00001"}, 422, None),
])
def test_over_shipping_and_bad_quantities_are_refused_and_nothing_moves(client, world, qtys, code, error):
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    before = client.get("/reports/stock", headers=w["h"]).json()
    r = ship_lines(client, w, so, qtys)
    assert r.status_code == code, r.text
    if error:
        assert r.json()["error"] == error
        line = lines_of(client, w, so)[w["widget"]]
        assert r.json()["detail"] == {"line_id": line["id"], "ordered": "4.0000", "shipped": "0.0000", "to_ship": "4.0000"}
    assert client.get("/reports/stock", headers=w["h"]).json() == before
    assert client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json() == []


def test_over_shipping_counts_what_earlier_shipments_took(client, world):
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    assert ship_lines(client, w, so, {"widget": "3"}).status_code == 201
    r = ship_lines(client, w, so, {"widget": "2"})
    assert r.status_code == 409 and r.json()["detail"]["to_ship"] == "1.0000"
    assert ship_lines(client, w, so, {"widget": "1"}).status_code == 201
    r = ship_lines(client, w, so, {"widget": "1"})
    assert r.status_code == 409 and r.json()["error"] == "Order is shipped, expected confirmed"


def test_unknown_or_repeated_lines_are_refused(client, world):
    w = world
    shop(client, w)
    so, other = sold(client, w, "4"), sold(client, w, "1")
    line = lines_of(client, w, so)[w["widget"]]["id"]
    elsewhere = lines_of(client, w, other)[w["widget"]]["id"]
    post = lambda lines: client.post(f"/sales-orders/{so}/shipments", headers=w["h"], json={"lines": lines})
    r = post([{"line_id": elsewhere, "qty": "1"}])
    assert r.status_code == 422 and r.json()["error"] == f"Line {elsewhere} is not on this order"
    r = post([{"line_id": line, "qty": "1"}, {"line_id": line, "qty": "1"}])
    assert r.status_code == 422 and r.json()["error"] == f"Line {line} is listed twice"
    assert post([]).status_code == 422


def test_a_shipment_ships_from_the_warehouse_its_stock_is_reserved_at(client, world):
    """R12 (c): each shipment names its warehouse; today it must be the one the order reserved its stock at."""
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    second = client.post("/warehouses", headers=w["h"], json={"code": "SECOND", "name": "Second"}).json()["id"]
    r = ship_lines(client, w, so, {"widget": "1"}, warehouse_id=second)
    assert r.status_code == 409 and r.json()["error"] == "This order's stock is reserved at another warehouse"
    assert r.json()["detail"] == {"code": "wrong_warehouse", "reserved_at": w["wh"]}
    other = signup(client, "Other Co", "boss@other.com")
    theirs = client.post("/warehouses", headers=other, json={"code": "W", "name": "W"}).json()["id"]
    r = ship_lines(client, w, so, {"widget": "1"}, warehouse_id=theirs)
    assert r.status_code == 404 and r.json()["error"] == "Warehouse not found"
    r = ship_lines(client, w, so, {"widget": "1"}, warehouse_id=w["wh"])
    assert r.status_code == 201 and r.json()["warehouse_id"] == w["wh"]


def test_a_shipment_is_idempotent_and_bound_to_its_lines(client, world):
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    first = ship_lines(client, w, so, {"widget": "1"}, key="ship-part-1")
    again = ship_lines(client, w, so, {"widget": "1"}, key="ship-part-1")
    assert first.status_code == 201 and again.status_code in (200, 201) and again.json() == first.json()
    assert len(client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()) == 1
    r = ship_lines(client, w, so, {"widget": "2"}, key="ship-part-1")
    assert r.status_code == 422 and r.json()["error"] == "Idempotency-Key was already used for a different request"


def test_a_partially_shipped_order_is_not_invoiced_whole_but_its_rest_can_be_cancelled(client, world):
    """The order's invoice call waits for the last shipment (each shipment is invoiced on its own: roadmap 1.5), and
    nothing is paid before an invoice. Cancel takes the unshipped rest (1.5): the order is then shipped, and invoiced
    for what it shipped."""
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    assert ship_lines(client, w, so, {"widget": "1"}).status_code == 201
    r = client.post(f"/sales-orders/{so}/invoice", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == "Order is partially_shipped, expected shipped"
    r = client.post(f"/sales-orders/{so}/payments", headers=w["h"], json={"amount": "1"})
    assert r.status_code == 409 and r.json()["error"] == "Only invoiced orders can be paid"
    r = client.post(f"/sales-orders/{so}/cancel", headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == "shipped", r.text
    assert ship_lines(client, w, so, {"widget": "1"}).status_code == 409
    r = client.post(f"/sales-orders/{so}/invoice", headers=w["h"])
    assert r.status_code == 200 and (r.json()["status"], r.json()["total"]) == ("invoiced", "59.00"), r.text


@pytest.mark.parametrize("status", ["draft", "invoiced", "paid", "cancelled"])
def test_only_confirmed_and_partially_shipped_orders_ship(client, world, status):
    w = world
    shop(client, w)
    so = at_status(client, w, status)
    r = ship_lines(client, w, so, {"widget": "1"})
    assert r.status_code == 409 and r.json()["error"] == f"Order is {status}, expected confirmed"


def at_status(client, w, status) -> int:
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["widget"], "qty": "4", "unit_price": "50"}]}).json()["id"]
    steps = {"draft": [], "confirmed": ["confirm"], "partially_shipped": ["confirm", "part"],
             "shipped": ["confirm", "ship"], "invoiced": ["confirm", "ship", "invoice"],
             "paid": ["confirm", "ship", "invoice", "pay"], "cancelled": ["cancel"]}[status]
    for step in steps:
        if step == "part":
            r = ship_lines(client, w, so, {"widget": "1"})
        elif step == "pay":
            due = client.get(f"/sales-orders/{so}", headers=w["h"]).json()["due"]
            r = client.post(f"/sales-orders/{so}/payments", headers=w["h"], json={"amount": due})
        else:
            r = client.post(f"/sales-orders/{so}/{step}", headers=w["h"], json=REASON if step == "cancel" else None)
        assert r.status_code in (200, 201), r.text
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == status
    return so


@pytest.mark.parametrize("status, after", [("partially_shipped", "confirmed"), ("shipped", "confirmed")])
def test_reversing_a_shipment_by_its_id(client, world, status, after):
    w = world
    shop(client, w)
    so = at_status(client, w, status)
    [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    path = f"/sales-orders/{so}/shipments/{s['id']}/reverse"
    r = client.post(path, headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == after, r.text
    r = client.post(path, headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json()["error"] == "Already reversed"
    assert_shipments_match_postings()


@pytest.mark.parametrize("status", ["invoiced", "paid"])
def test_an_invoiced_orders_shipment_is_not_reversed(client, world, status):
    w = world
    shop(client, w)
    so = at_status(client, w, status)
    [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    r = client.post(f"/sales-orders/{so}/shipments/{s['id']}/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json()["error"] == f"Order is {status}, expected shipped"


def test_a_shipment_of_another_order_or_company_is_not_found(client, world):
    w = world
    shop(client, w)
    so, other = at_status(client, w, "shipped"), at_status(client, w, "shipped")
    [s] = client.get(f"/sales-orders/{other}/shipments", headers=w["h"]).json()
    r = client.post(f"/sales-orders/{so}/shipments/{s['id']}/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 404 and r.json()["error"] == "Shipment not found"
    stranger = signup(client, "Other Co", "boss@other.com")
    assert client.post(f"/sales-orders/{other}/shipments/{s['id']}/reverse", headers=stranger, json=REASON).status_code in (403, 404)
    assert client.post(f"/sales-orders/{other}/shipments", headers=stranger,
                       json={"lines": [{"line_id": 1, "qty": "1"}]}).status_code == 404


def test_an_order_with_no_posted_shipment_has_none_to_reverse(client, world):
    """Draft and confirmed orders: no shipment of theirs to reverse (404, as for any id not on the order); a reversed
    shipment stays reversed, also once its order is confirmed again or cancelled (409). Nothing is posted."""
    w = world
    shop(client, w)
    draft, confirmed, so = (at_status(client, w, s) for s in ("draft", "confirmed", "shipped"))
    [s] = client.get(f"/sales-orders/{so}/shipments", headers=w["h"]).json()
    rev = lambda o: client.post(f"/sales-orders/{o}/shipments/{s['id']}/reverse", headers=w["h"], json=REASON)
    assert rev(so).status_code == 200
    counts = posting_counts()
    for o in (draft, confirmed):
        r = rev(o)
        assert r.status_code == 404 and r.json()["error"] == "Shipment not found"
    r = rev(so)
    assert r.status_code == 409 and r.json()["error"] == "Already reversed"
    assert client.post(f"/sales-orders/{so}/cancel", headers=w["h"], json=REASON).status_code == 200
    r = rev(so)
    assert r.status_code == 409 and r.json()["error"] == "Already reversed"
    assert posting_counts() == counts


def test_the_old_reverse_call_refuses_an_order_with_more_than_one_shipment(client, world):
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    ids = [ship_lines(client, w, so, {"widget": q}).json()["id"] for q in ("1", "3")]
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json()["error"] == "This order has more than one shipment: reverse each one by its id"
    assert r.json()["detail"] == {"shipment_ids": ids}
    r = client.post(f"/sales-orders/{so}/shipments/{ids[1]}/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == "partially_shipped"     # shipped -> partially shipped
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["h"], json=REASON)   # one left: as before
    assert r.status_code == 200 and r.json()["status"] == "confirmed"


def test_only_sales_ships_and_only_reversers_reverse(client, world):
    w = world
    shop(client, w)
    so = sold(client, w, "4")
    viewer = user(client, w, "stores@acme.com", "warehouse")   # no sales.write
    assert ship_lines(client, w, so, {"widget": "1"}, h=viewer).status_code == 403
    seller = user(client, w, "sales@acme.com", "sales")
    s = ship_lines(client, w, so, {"widget": "1"}, h=seller).json()
    path = f"/sales-orders/{so}/shipments/{s['id']}/reverse"
    assert client.post(path, headers=seller, json=REASON).status_code == 403          # posting.reverse
    acct = user(client, w, "acct@acme.com", "accountant")
    assert client.post(path, headers=acct, json=REASON).status_code == 200
