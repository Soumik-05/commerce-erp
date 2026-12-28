"""Stock reservation (roadmap 1.1): confirming a sales order reserves its lines' stock at its warehouse; available = on
hand - reserved. Shipping consumes the reservation; a shipment reversal reserves the stock that came back. Every path
that lowers stock answers 409 when it would take reserved stock, so the database's own check is never what stops it."""
import logging
from decimal import Decimal

import sqlalchemy as sa

from tests.conftest import make_widgets, stock_up

REASON = {"reason": "posted by mistake"}


def order(client, w, item, qty, h=None):
    r = client.post("/sales-orders", headers=h or w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                    "lines": [{"item_id": w[item], "qty": qty, "unit_price": "500"}]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def confirm(client, w, so):
    return client.post(f"/sales-orders/{so}/confirm", headers=w["h"])


def stock(client, w) -> dict:
    """{sku: (on hand, reserved, available)} from the stock report."""
    return {r["sku"]: (Decimal(r["qty"]), Decimal(r["reserved"]), Decimal(r["available"]))
            for r in client.get("/reports/stock", headers=w["h"]).json()}


def consistent(client, w) -> bool:
    return client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()["consistent"]


def test_confirm_is_refused_when_available_stock_is_short_even_if_on_hand_covers_it(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w, "5")
    first = order(client, w, "widget", "4")
    assert confirm(client, w, first).status_code == 200
    second = order(client, w, "widget", "2")                      # 5 on hand would cover it; 1 is available
    r = confirm(client, w, second)
    assert r.status_code == 409 and r.json() == {"error": "Insufficient stock", "detail": {
        "item_id": w["widget"], "warehouse_id": w["wh"], "required": "2.0000", "available": "1.0000"}}
    assert client.get(f"/sales-orders/{second}", headers=w["h"]).json()["status"] == "draft"
    assert stock(client, w)["WIDGET"] == (5, 4, 1)                 # nothing reserved by the refused confirm
    assert confirm(client, w, order(client, w, "widget", "1")).status_code == 200   # the last one still can be
    assert stock(client, w)["WIDGET"] == (5, 5, 0)
    assert consistent(client, w)


def test_confirm_with_no_stock_at_all_is_refused(client, world):
    w = world
    r = confirm(client, w, order(client, w, "widget", "1"))
    assert r.status_code == 409 and r.json()["detail"] == {
        "item_id": w["widget"], "warehouse_id": w["wh"], "required": "1.0000", "available": "0"}


def test_two_lines_of_one_item_are_reserved_together(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w, "3")
    lines = [{"item_id": w["widget"], "qty": q, "unit_price": "500"} for q in ("2", "2")]
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": lines}).json()["id"]
    r = confirm(client, w, so)                                    # 4 wanted, 3 on hand: the second line is short
    assert r.status_code == 409 and r.json()["detail"]["available"] == "1.0000"
    assert stock(client, w)["WIDGET"] == (3, 0, 3)


def test_the_stock_report_shows_on_hand_reserved_and_available_and_reorders_on_available(client, world):
    w = world
    stock_up(client, w, steel_qty="60")                           # steel's reorder level is 50
    assert stock(client, w)["STEEL"] == (60, 0, 60)
    assert "STEEL" not in [r["sku"] for r in client.get("/reports/shortages", headers=w["h"]).json()]
    assert confirm(client, w, order(client, w, "steel", "15")).status_code == 200
    row = next(r for r in client.get("/reports/stock", headers=w["h"]).json() if r["sku"] == "STEEL")
    assert (row["qty"], row["reserved"], row["available"], row["below_reorder"]) == ("60.0000", "15.0000", "45.0000", True)
    assert "STEEL" in [r["sku"] for r in client.get("/reports/shortages", headers=w["h"]).json()]
    assert stock(client, w)["WIDGET"] == (0, 0, 0)                # an item never stocked
    assert consistent(client, w)


def test_shipping_consumes_the_reservation_and_a_shipment_reversal_reserves_again(client, world):
    w = world
    stock_up(client, w)
    make_widgets(client, w, "5")
    so = order(client, w, "widget", "4")
    assert confirm(client, w, so).status_code == 200
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200
    assert stock(client, w)["WIDGET"] == (1, 0, 1)
    r = client.post(f"/sales-orders/{so}/shipment/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert stock(client, w)["WIDGET"] == (5, 4, 1)                 # back, and held for the order again
    assert confirm(client, w, order(client, w, "widget", "2")).status_code == 409
    assert client.post(f"/sales-orders/{so}/ship", headers=w["h"]).status_code == 200      # it ships again
    assert stock(client, w)["WIDGET"] == (1, 0, 1)
    assert consistent(client, w)


def test_ship_without_a_reservation_is_a_409_that_is_logged_and_moves_nothing(client, world, caplog):
    """A confirmed order always holds its reservation (confirm, the 1.1 migration's backfill). One that does not can
    only come from data written by hand: ship refuses it, never takes free stock in its place."""
    from app.core.db import engine
    w = world
    stock_up(client, w)
    make_widgets(client, w, "5")
    so = order(client, w, "widget", "2")
    with engine.begin() as c:                                     # confirmed without confirm: no reservation
        c.execute(sa.text("UPDATE sales_orders SET status = 'confirmed' WHERE id = :so"), {"so": so})
    line = client.get(f"/sales-orders/{so}", headers=w["h"]).json()
    caplog.set_level(logging.WARNING, logger="erp.sales")
    r = client.post(f"/sales-orders/{so}/ship", headers=w["h"])
    assert r.status_code == 409 and r.json()["error"] == "This order's stock is not reserved"
    assert r.json()["detail"]["code"] == "reservation_missing" and len(r.json()["detail"]["line_ids"]) == 1
    assert any(f"sales order {so}" in m and "reservation_missing" in m for m in (x.getMessage() for x in caplog.records))
    assert client.get(f"/sales-orders/{so}", headers=w["h"]).json()["status"] == line["status"] == "confirmed"
    assert stock(client, w)["WIDGET"] == (5, 0, 5)
    assert consistent(client, w)


def test_a_partial_consume_takes_exactly_what_it_is_asked_and_never_more_than_a_line_holds(client, world):
    """Roadmap 1.3: a partial shipment consumes only its lines' quantities; the rest stays reserved for the order.
    Asking for more than a line holds (at that warehouse) is a programming error: the sales module checks first."""
    import pytest

    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.modules.identity import service as identity
    from app.modules.inventory import service as inventory
    w = world
    stock_up(client, w)
    so = order(client, w, "steel", "5")
    assert confirm(client, w, so).status_code == 200
    line = client.get(f"/sales-orders/{so}", headers=w["h"]).json()["lines"][0]["id"]
    with SessionLocal() as db:
        admin = identity.user_by_email(db, "admin@acme.com")
        ctx = Ctx(admin.id, admin.tenant_id, admin.role)
        for too_much in (inventory.ReservationLine(line, w["steel"], w["wh"], Decimal("6")),
                         inventory.ReservationLine(line + 1, w["steel"], w["wh"], Decimal("1")),
                         inventory.ReservationLine(line, w["bolt"], w["wh"], Decimal("1"))):
            with pytest.raises(RuntimeError, match="does not hold"):
                inventory.unreserve(db, ctx, "SO", so, "CONSUME", [too_much])
        inventory.unreserve(db, ctx, "SO", so, "CONSUME", [inventory.ReservationLine(line, w["steel"], w["wh"], Decimal("2"))])
        assert inventory.reserved_for(db, ctx.tenant_id, "SO", so) == {line: Decimal("3")}
        db.commit()
    assert stock(client, w)["STEEL"] == (100, 3, 97)
    assert consistent(client, w)


# ---- every path that lowers stock: 409, never the database's check (a 500)
def test_production_cannot_consume_reserved_components(client, world):
    w = world
    stock_up(client, w)                                           # 100 steel; a widget takes 2
    assert confirm(client, w, order(client, w, "steel", "95")).status_code == 200
    mo, r = make_widgets(client, w, "10")
    assert r.status_code == 409 and r.json()["error"] == "Material shortage"
    steel = next(d for d in r.json()["detail"] if int(d["item_id"]) == w["steel"])
    assert {k: Decimal(steel[k]) for k in ("required", "on_hand", "reserved", "available", "shortage")} == {
        "required": 20, "on_hand": 100, "reserved": 95, "available": 5, "shortage": 15}
    need = client.get(f"/production-orders/{mo['id']}/requirements", headers=w["h"]).json()
    assert [Decimal(n["available"]) for n in need if n["item_id"] == w["steel"]] == [5]
    assert stock(client, w)["STEEL"] == (100, 95, 5)
    assert consistent(client, w)


def test_a_receipt_reversal_cannot_take_reserved_stock(client, world):
    w = world
    po = stock_up(client, w)
    assert confirm(client, w, order(client, w, "steel", "60")).status_code == 200
    receipt = client.get(f"/purchase-orders/{po['id']}/receipts", headers=w["h"]).json()[-1]
    r = client.post(f"/purchase-orders/{po['id']}/receipts/{receipt['id']}/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json() == {"error": "Stock from this posting is reserved for sales orders",
                                                 "detail": {"item_id": w["steel"], "warehouse_id": w["wh"],
                                                            "reserved": "60.0000", "on_hand_after": "0.0000"}}
    assert stock(client, w)["STEEL"] == (100, 60, 40)
    assert consistent(client, w)


def test_a_production_completion_reversal_cannot_take_reserved_output(client, world):
    w = world
    stock_up(client, w)
    mo, done = make_widgets(client, w, "10")
    assert done.status_code == 200
    assert confirm(client, w, order(client, w, "widget", "5")).status_code == 200
    r = client.post(f"/production-orders/{mo['id']}/completion/reverse", headers=w["h"], json=REASON)
    assert r.status_code == 409 and r.json()["error"] == "Stock from this posting is reserved for sales orders"
    assert r.json()["detail"]["item_id"] == w["widget"]
    assert stock(client, w)["WIDGET"] == (10, 5, 5)
    assert consistent(client, w)


def test_reconcile_flags_a_reserved_total_that_does_not_match_the_reservations(client, world):
    from app.core.db import engine
    w = world
    stock_up(client, w)
    assert confirm(client, w, order(client, w, "steel", "5")).status_code == 200
    assert consistent(client, w)
    with engine.begin() as c:                                     # a total out of step with its rows
        c.execute(sa.text("UPDATE stock_balances SET reserved = 4 WHERE item_id = :i"), {"i": w["steel"]})
    got = client.get("/reports/stock-ledger/reconcile", headers=w["h"]).json()
    assert got == {"consistent": False, "mismatches": [{"item_id": w["steel"], "warehouse_id": w["wh"]}]}


def test_a_sales_order_has_no_route_that_edits_it_after_creation():
    """Lines cannot be edited (roadmap 1.1 decision): a confirmed order's reservation is exactly its lines. A route
    that changes an order's lines must refuse a confirmed order or reserve again."""
    from app.main import app
    routes = {(m.upper(), p) for p, ops in app.openapi()["paths"].items() if p.startswith("/sales-orders") for m in ops}
    assert not {m for m, _ in routes} - {"GET", "POST"}
    assert {p for m, p in routes if m == "POST"} == {
        "/sales-orders", "/sales-orders/{so_id}/confirm", "/sales-orders/{so_id}/ship", "/sales-orders/{so_id}/invoice",
        "/sales-orders/{so_id}/payments", "/sales-orders/{so_id}/shipment/reverse", "/sales-orders/{so_id}/cancel",
        "/sales-orders/{so_id}/payments/{payment_id}/reverse", "/sales-orders/{so_id}/shipments",
        "/sales-orders/{so_id}/shipments/{shipment_id}/reverse",   # shipments (1.3) take no more than each line holds
        "/sales-orders/{so_id}/shipments/{shipment_id}/invoice",   # invoices (1.5) bill what shipped; cancel of the
        # unshipped rest (1.5) releases exactly the reservation of what it cancels; returns (1.7) reserve nothing: they
        # bring back shipped goods and never change the lines' quantities, nor do their credit notes (money only)
        "/sales-orders/{so_id}/shipments/{shipment_id}/returns", "/sales-orders/{so_id}/returns/{return_id}/reverse",
        "/sales-orders/{so_id}/returns/{return_id}/credit-note"}
