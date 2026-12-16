"""The schema is as strict as the code (R11): a journal line has exactly one side; every status, kind, type, role and
ref_type has a CHECK listing the values the code writes; every user id names a user of the same company, and every
audit row a company. Even the owner (erp_app could not get this far) cannot write a row the code never writes. The
test databases are built by `alembic upgrade head`, so these are the migrations' constraints. PostgreSQL only."""
import re

import pytest
import sqlalchemy as sa

from tests.conftest import ON_PG, bill_received, make_widgets, signup, stock_up

pytestmark = pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")


def refused(c, constraint: str, *statements: str, **params):
    """Each statement in one savepoint, which the named constraint must refuse (it is rolled back)."""
    with pytest.raises(sa.exc.IntegrityError, match=rf'"({constraint})"'):
        with c.begin_nested():
            for statement in statements:
                c.execute(sa.text(statement), params)


def quoted(sql: str) -> list[str]:
    return sorted(re.findall(r"'([^']*)'", sql))


def test_rows_the_code_never_writes_are_refused_even_for_the_owner(client, world):
    from app.core.db import engine
    w, h = world, world["h"]
    po = stock_up(client, w)                                       # PO, goods receipt, postings, stock, audit rows
    bill_received(client, w, po["id"])
    make_widgets(client, w, "2")
    so = client.post("/sales-orders", headers=h, json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["widget"], "qty": "1", "unit_price": "500"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=h).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/ship", headers={**h, "Idempotency-Key": "ship-1"}).status_code == 200
    signup(client, "Other Co", "other@other.com")
    with engine.connect() as c:
        ids = dict(c.execute(sa.text("SELECT email, id FROM users")).all())
        t = c.execute(sa.text("SELECT tenant_id FROM users WHERE email = 'admin@acme.com'")).scalar()
        day = c.execute(sa.text("SELECT max(entry_date) FROM journal_entries")).scalar()
        p = {"t": t, "admin": ids["admin@acme.com"], "stranger": ids["other@other.com"], "d": day}
        entry = ("INSERT INTO journal_entries (id, tenant_id, ref_type, ref_id, memo, entry_date, created_at, user_id) "
                 "VALUES (900001, :t, {ref}, 1, 'by hand', :d, now(), {user})")
        line = ("INSERT INTO journal_lines (tenant_id, entry_id, account_id, debit, credit) "
                "SELECT :t, 900001, id, {dr}, {cr} FROM accounts WHERE tenant_id = :t AND code = '1000'")
        move = ("INSERT INTO stock_ledger (tenant_id, item_id, warehouse_id, qty_delta, value_delta, ref_type, ref_id, "
                "user_id, entry_date, created_at) SELECT tenant_id, item_id, warehouse_id, qty_delta, value_delta, {ref}, "
                "ref_id, {user}, entry_date, now() FROM stock_ledger WHERE tenant_id = :t ORDER BY id LIMIT 1")
        audit = ("INSERT INTO audit_log (tenant_id, user_id, entity, entity_id, action, detail, created_at) "
                 "VALUES ({tenant}, {user}, 'e', 1, 'a', '{{}}', now())")

        # (a) a journal line has a debit or a credit, never both, never neither
        refused(c, "ck_journal_lines_one_side", entry.format(ref="'OPENING'", user=":admin"),
                line.format(dr=5, cr=5), **p)
        refused(c, "ck_journal_lines_one_side", entry.format(ref="'OPENING'", user=":admin"),
                line.format(dr=0, cr=0), **p)
        # (b) only the values the code writes
        for constraint, statement in (
                ("ck_items_kind", "UPDATE items SET kind = 'service' WHERE tenant_id = :t"),
                ("ck_partners_kind", "UPDATE partners SET kind = 'both' WHERE tenant_id = :t"),
                ("ck_accounts_type", "UPDATE accounts SET type = 'revenue' WHERE tenant_id = :t"),
                ("ck_users_role", "UPDATE users SET role = 'root' WHERE id = :admin"),
                ("ck_purchase_orders_status", "UPDATE purchase_orders SET status = 'closed' WHERE tenant_id = :t"),
                ("ck_production_orders_status", "UPDATE production_orders SET status = 'done' WHERE tenant_id = :t"),
                ("ck_sales_orders_status", "UPDATE sales_orders SET status = 'returned' WHERE tenant_id = :t"),
                ("ck_journal_entries_ref_type", entry.format(ref="'MANUAL'", user=":admin")),
                ("ck_stock_ledger_ref_type", move.format(ref="'ADJUST'", user="user_id"))):
            refused(c, constraint, statement, **p)
        # (c) user ids name a user of the same company (another company's user is refused too), audit rows a company
        for constraint, statement in (
                ("fk_purchase_orders_created_by", "UPDATE purchase_orders SET created_by = :stranger WHERE tenant_id = :t"),
                ("fk_purchase_orders_approved_by", "UPDATE purchase_orders SET approved_by = 999999 WHERE tenant_id = :t"),
                ("fk_goods_receipts_created_by", "UPDATE goods_receipts SET created_by = :stranger WHERE tenant_id = :t"),
                ("fk_supplier_bills_created_by", "UPDATE supplier_bills SET created_by = :stranger WHERE tenant_id = :t"),
                ("fk_supplier_bills_approved_by", "UPDATE supplier_bills SET approved_by = :stranger WHERE tenant_id = :t"),
                ("fk_journal_entries_user_id", entry.format(ref="'OPENING'", user=":stranger")),
                ("fk_stock_ledger_user_id", move.format(ref="ref_type", user=":stranger")),
                ("fk_idempotency_keys_user_id", "UPDATE idempotency_keys SET user_id = :stranger WHERE tenant_id = :t"),
                ("fk_audit_log_user_id", audit.format(tenant=":t", user=":stranger")),
                # a company that does not exist has no users either: whichever of the two keys is checked first
                ("fk_audit_log_tenant_id|fk_audit_log_user_id", audit.format(tenant="999999", user=":admin"))):
            refused(c, constraint, statement, **p)
        # the rows the code wrote are all there, and each statement above was refused for that one reason
        assert c.execute(sa.text(entry.format(ref="'OPENING'", user=":admin")), p).rowcount == 1
        assert c.execute(sa.text(line.format(dr=5, cr=0)), p).rowcount == 1
        assert c.execute(sa.text(line.replace("'1000'", "'1100'").format(dr=0, cr=5)), p).rowcount == 1
        assert c.execute(sa.text(audit.format(tenant=":t", user=":admin")), p).rowcount == 1
        c.rollback()


def test_every_check_in_the_models_is_in_the_migrated_database_with_the_same_values(client):
    """Alembic's check compares tables, columns, keys and indexes but not CHECK constraints: this does. The models'
    CHECKs (the value lists of R11 among them) and the ones `alembic upgrade head` built must be the same, named alike
    and listing the same values."""
    import app.registry  # noqa: F401  every model
    from app.core.db import Base, engine
    model = {c.name: (t.name, quoted(str(c.sqltext))) for t in Base.metadata.tables.values()
             for c in t.constraints if isinstance(c, sa.CheckConstraint)}
    assert None not in model                                       # every CHECK is named, so migrations can name it
    with engine.connect() as c:
        rows = c.execute(sa.text("SELECT conname, conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint "
                                 "WHERE contype = 'c' AND connamespace = 'public'::regnamespace")).all()
    assert {name: (table, quoted(definition)) for name, table, definition in rows} == model


def test_the_roles_the_database_takes_are_the_roles_with_permissions():
    from app.modules.identity.models import ROLES
    from app.modules.identity.service import PERMISSIONS
    assert sorted(ROLES) == sorted(PERMISSIONS)


RESERVATION = ("INSERT INTO stock_reservations (tenant_id, item_id, warehouse_id, qty_delta, kind, ref_type, ref_id, "
               "line_id, user_id, created_at) VALUES (:t, :steel, :wh, {qty}, {kind}, {ref}, :so, :line, {user}, now())")


def reserved_steel(client, w):
    """Five steel reserved by a confirmed order; ids for the statements: tenant, users, the order and its line."""
    from app.core.db import engine
    stock_up(client, w)
    so = client.post("/sales-orders", headers=w["h"], json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["steel"], "qty": "5", "unit_price": "20"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=w["h"]).status_code == 200
    signup(client, "Other Co", "other@other.com")
    with engine.connect() as c:
        ids = dict(c.execute(sa.text("SELECT email, id FROM users")).all())
        t, ref_id, line = c.execute(sa.text("SELECT tenant_id, ref_id, line_id FROM stock_reservations")).one()
    return {"t": t, "admin": ids["admin@acme.com"], "stranger": ids["other@other.com"], "so": ref_id, "line": line,
            "steel": w["steel"], "wh": w["wh"]}


def test_reservations_never_go_negative_or_above_stock_even_for_the_owner(client, world):
    """Roadmap 1.1: an item's reserved total stays between 0 and what is on hand; a reservation row reserves (more
    than 0) or releases or consumes (less than 0), for a sales order, by a user of the company; no line's reservation
    goes below 0. The API never reaches these (its own checks answer 409 first)."""
    from app.core.db import engine
    p = reserved_steel(client, world)
    row = lambda qty, kind, ref="'SO'", user=":admin": RESERVATION.format(qty=qty, kind=kind, ref=ref, user=user)
    balance = "UPDATE stock_balances SET reserved = {} WHERE tenant_id = :t AND item_id = :steel"
    with engine.connect() as c:
        for constraint, statement in (
                ("ck_stock_reserved", balance.format("qty + 1")),
                ("ck_stock_reserved", balance.format("-1")),
                ("ck_stock_reservations_kind", row(1, "'HOLD'")),
                ("ck_stock_reservations_ref_type", row(1, "'RESERVE'", ref="'PO'")),
                ("ck_stock_reservations_qty", row(0, "'RELEASE'")),
                ("ck_stock_reservations_sign", row(-1, "'RESERVE'")),
                ("ck_stock_reservations_sign", row(1, "'CONSUME'")),
                ("fk_stock_reservations_user_id", row(1, "'RESERVE'", user=":stranger"))):
            refused(c, constraint, statement, **p)
        with pytest.raises(sa.exc.DBAPIError, match="would go below 0"):
            with c.begin_nested():
                c.execute(sa.text(row(-6, "'RELEASE'")), p)
        assert c.execute(sa.text(row(-5, "'RELEASE'")), p).rowcount == 1          # exactly what the line holds
        assert c.execute(sa.text(balance.format("qty")), p).rowcount == 1         # all of it reserved: allowed
        c.rollback()


def test_reservations_are_append_only_even_for_the_owner(client, world):
    from app.core.db import engine
    reserved_steel(client, world)
    for statement in ("UPDATE stock_reservations SET qty_delta = 1", "DELETE FROM stock_reservations",
                      "TRUNCATE stock_reservations"):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError, match="append-only"):
            c.execute(sa.text(statement))
    with engine.connect() as c:
        assert c.execute(sa.text("SELECT count(*) FROM stock_reservations")).scalar() == 1


def test_shipments_hold_only_what_the_code_writes_even_for_the_owner(client, world):
    """Roadmap 1.3: an order line never counts more shipped than ordered, nor less than nothing; a shipment is posted or
    reversed, at a value of 0 or more, by a user of its company, for an order of its company, and its entry is no other
    shipment's; a shipment line ships more than 0 by a stock movement no other line has. The API never reaches these."""
    from app.core.db import engine
    w, h = world, world["h"]
    stock_up(client, w)
    so = client.post("/sales-orders", headers=h, json={"customer_id": w["cust"], "warehouse_id": w["wh"],
                     "lines": [{"item_id": w["steel"], "qty": "5", "unit_price": "20"}]}).json()
    assert client.post(f"/sales-orders/{so['id']}/confirm", headers=h).status_code == 200
    assert client.post(f"/sales-orders/{so['id']}/ship", headers=h).status_code == 200
    other = signup(client, "Other Co", "other@other.com")
    theirs = client.post("/partners", headers=other, json={"kind": "customer", "name": "C", "state_code": "27"}).json()["id"]
    wh = client.post("/warehouses", headers=other, json={"code": "W", "name": "W"}).json()["id"]
    item = client.post("/items", headers=other, json={"sku": "S", "name": "S", "kind": "raw", "gst_rate": "18"}).json()["id"]
    their_so = client.post("/sales-orders", headers=other, json={"customer_id": theirs, "warehouse_id": wh,
                           "lines": [{"item_id": item, "qty": "1", "unit_price": "1"}]}).json()["id"]
    with engine.connect() as c:
        ids = dict(c.execute(sa.text("SELECT email, id FROM users")).all())
        s, entry, line, ledger = c.execute(sa.text(
            "SELECT s.id, s.entry_id, l.id, l.ledger_id FROM shipments s JOIN shipment_lines l ON l.shipment_id = s.id")).one()
        p = {"so": so["id"], "s": s, "entry": entry, "line": line, "ledger": ledger, "stranger": ids["other@other.com"],
             "their_so": their_so}
        copy = ("INSERT INTO shipments (tenant_id, number, so_id, warehouse_id, entry_date, value, entry_id, status, "
                "created_by, created_at) SELECT tenant_id, 'SH-X', {so}, warehouse_id, entry_date, value, {entry}, status, "
                "created_by, now() FROM shipments WHERE id = :s")
        receipt_entry = "(SELECT min(id) FROM journal_entries WHERE ref_type = 'PO_RECEIPT')"   # no shipment's
        copy_line = ("INSERT INTO shipment_lines (tenant_id, shipment_id, so_line_id, item_id, qty, value, ledger_id) "
                     "SELECT tenant_id, (SELECT id FROM shipments WHERE number = 'SH-X'), so_line_id, item_id, qty, value, "
                     "ledger_id FROM shipment_lines WHERE id = :line")
        refused(c, "uq_shipment_lines_ledger_id", copy.format(so="so_id", entry=receipt_entry), copy_line, **p)
        for constraint, statement in (
                ("ck_so_lines_shipped", "UPDATE so_lines SET shipped_qty = qty + 1 WHERE so_id = :so"),
                ("ck_so_lines_shipped", "UPDATE so_lines SET shipped_qty = -1 WHERE so_id = :so"),
                ("ck_shipments_status", "UPDATE shipments SET status = 'void' WHERE id = :s"),
                ("ck_shipments_value", "UPDATE shipments SET value = -1 WHERE id = :s"),
                ("fk_shipments_created_by", "UPDATE shipments SET created_by = :stranger WHERE id = :s"),
                ("fk_shipments_so_id", "UPDATE shipments SET so_id = :their_so WHERE id = :s"),
                ("uq_shipments_entry_id", copy.format(so="so_id", entry="entry_id")),
                ("ck_shipment_lines_qty", "UPDATE shipment_lines SET qty = 0 WHERE id = :line"),
                ("ck_shipment_lines_value", "UPDATE shipment_lines SET value = -1 WHERE id = :line")):
            refused(c, constraint, statement, **p)
        c.rollback()
