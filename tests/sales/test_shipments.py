"""Shipment documents (roadmap 1.3): every shipment of a sales order is a numbered document, its lines pointing at the
stock movements that issued them and itself at its cost-of-goods-sold entry, so one shipment can be reversed exactly.
Numbers run per company and financial year (April to March): SH-2026-27-00001."""
from decimal import Decimal

import sqlalchemy as sa

from tests.conftest import assert_shipments_match_postings, make_widgets, signup, stock_up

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
    o = {"h": other, "steel": mk("/items", {"sku": "STEEL", "name": "Steel", "kind": "raw"}),
         "bolt": mk("/items", {"sku": "BOLT", "name": "Bolt", "kind": "raw"}),
         "widget": mk("/items", {"sku": "WIDGET", "name": "Widget", "kind": "finished"}),
         "wh": mk("/warehouses", {"code": "MAIN", "name": "Main"}),
         "vendor": mk("/partners", {"kind": "vendor", "name": "V"}), "cust": mk("/partners", {"kind": "customer", "name": "C"})}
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
