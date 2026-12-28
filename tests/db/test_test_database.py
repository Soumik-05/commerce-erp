"""Risk R1: the suite runs on the real migrated schema. These tests prove that the database the API uses during a
test has the production triggers active, so code that edits the ledger or books an unbalanced entry fails in the
suite instead of first in production."""
from datetime import timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.db import SessionLocal, engine
from app.core.errors import DomainError
from app.modules.finance import service as finance
from app.modules.finance.models import Account, JournalEntry, JournalLine
from app.modules.inventory.models import StockLedger

from tests.conftest import ON_PG, ROOT, stock_up

pytestmark = pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL): SQLite has no triggers")

APPEND_ONLY = ("stock_ledger", "journal_entries", "journal_lines", "audit_log", "invoices", "invoice_lines",
               "receipt_allocations", "sales_return_lines", "credit_notes", "credit_note_lines", "customer_refunds")
TRIGGERS = sorted([f"trg_{kind}_{t}" for t in APPEND_ONLY for kind in ("append_only", "no_truncate")]
                  + ["trg_journal_balanced", "trg_open_period_journal_entries", "trg_open_period_stock_ledger",
                     "trg_reversal_journal_entries", "trg_reversal_journal_lines", "trg_reversal_stock_ledger",
                     "trg_append_only_stock_reservations", "trg_no_truncate_stock_reservations",
                     "trg_reservation_not_negative", "trg_invoice_lines_shipped", "trg_shipments_invoiced",
                     "trg_receipt_allocations_check", "trg_customer_receipts_change", "trg_customer_receipts_posted",
                     "trg_invoice_balances_total", "trg_sales_return_lines_check", "trg_sales_returns_change",
                     "trg_no_truncate_sales_returns", "trg_credit_notes_check", "trg_credit_note_lines_check",
                     "trg_customer_refunds_check",
                     "trg_append_only_vendor_return_lines", "trg_no_truncate_vendor_return_lines",
                     "trg_no_truncate_vendor_returns", "trg_vendor_return_lines_check", "trg_vendor_returns_change",
                     "trg_append_only_supplier_debit_note_lines", "trg_no_truncate_supplier_debit_note_lines",
                     "trg_no_truncate_supplier_debit_notes", "trg_debit_note_lines_check", "trg_debit_notes_change",
                     "trg_append_only_supplier_payment_allocations", "trg_no_truncate_supplier_payment_allocations",
                     "trg_supplier_payment_allocations_check", "trg_supplier_payments_change",
                     "trg_supplier_payments_posted", "trg_bill_balances_total"])


def test_test_database_is_built_by_migrations(client):
    head = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
    with engine.connect() as c:
        assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalars().all() == [head]
        assert sorted(c.execute(sa.text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars()) == TRIGGERS


def test_updating_a_stock_ledger_row_fails(client, world):
    stock_up(client, world)  # the API writes the ledger rows
    with SessionLocal() as db:
        row = db.scalars(sa.select(StockLedger).order_by(StockLedger.id).limit(1)).one()
        row_id, before = row.id, row.qty_delta
        row.qty_delta += 1
        with pytest.raises(sa.exc.DBAPIError, match="UPDATE on stock_ledger is not allowed: this table is append-only"):
            db.commit()
    with SessionLocal() as db:
        assert db.get(StockLedger, row_id).qty_delta == before
    assert client.get("/reports/stock-ledger/reconcile", headers=world["h"]).json()["consistent"]


def test_deleting_a_journal_line_fails(client, world):
    stock_up(client, world)  # the receipt posts a journal entry
    with SessionLocal() as db:
        line = db.scalars(sa.select(JournalLine).order_by(JournalLine.id).limit(1)).one()
        line_id = line.id
        db.delete(line)
        with pytest.raises(sa.exc.DBAPIError, match="DELETE on journal_lines is not allowed: this table is append-only"):
            db.commit()
    with SessionLocal() as db:
        assert db.get(JournalLine, line_id) is not None


def test_posting_an_unbalanced_journal_entry_fails(client, world):
    with SessionLocal() as db:
        accounts = {a.code: a for a in db.scalars(sa.select(Account))}
        tenant_id = accounts["1200"].tenant_id
        today = finance.today(db, tenant_id)                     # the company's date (R24), not the machine's
        # the service refuses it ...
        with pytest.raises(DomainError, match="Unbalanced journal entry"):
            finance.post_journal(db, tenant_id, "OPENING", 1, "", [("1200", Decimal("100"), Decimal("0")),
                                                                ("2000", Decimal("0"), Decimal("60"))],
                                 entry_date=today, user_id=1)
        # ... and the database refuses it at commit even when code bypasses the service
        entry = JournalEntry(tenant_id=tenant_id, ref_type="OPENING", ref_id=1, memo="", entry_date=today)
        entry.lines += [JournalLine(account_id=accounts["1200"].id, debit=Decimal("100"), credit=Decimal("0")),
                        JournalLine(account_id=accounts["2000"].id, debit=Decimal("0"), credit=Decimal("60"))]
        db.add(entry)
        db.flush()  # the inserts themselves succeed: the balance check is deferred to commit
        with pytest.raises(sa.exc.DBAPIError, match=r"is unbalanced: debit 100\.00 <> credit 60\.00"):
            db.commit()
    with SessionLocal() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(JournalEntry)
                         .where(JournalEntry.ref_type == "OPENING")) == 0


def test_rows_dated_in_a_closed_period_are_refused_by_the_database(client, world, books_at):
    """Roadmap 0.2.5. The service refuses such postings first (409); this is the backstop for code that bypasses it."""
    books_at("2026-12-13T06:30:00+00:00")
    stock_up(client, world)                                                  # dated 13 December
    assert client.post("/periods/2026-11/close", headers=world["h"]).status_code == 200
    with engine.connect() as c:
        tenant, item, wh = c.execute(sa.text("SELECT tenant_id, item_id, warehouse_id FROM stock_ledger LIMIT 1")).one()
        rows = {"journal_entries": "INSERT INTO journal_entries (tenant_id, ref_type, ref_id, memo, entry_date, created_at) "
                                   "VALUES (:t, 'OPENING', 1, '', :d, now())",
                "stock_ledger": "INSERT INTO stock_ledger (tenant_id, item_id, warehouse_id, qty_delta, value_delta, "
                                "ref_type, ref_id, user_id, entry_date, created_at) VALUES (:t, :i, :w, 1, 1, 'OPENING', 1, 1, :d, now())"}
        for table, insert in rows.items():
            with pytest.raises(sa.exc.DBAPIError, match=rf"{table} row dated 2026-11-30 is in a closed period "
                                                        r"\(the books are closed through 2026-11-30\)"):
                c.execute(sa.text(insert), {"t": tenant, "i": item, "w": wh, "d": "2026-11-30"})
            c.rollback()
            c.execute(sa.text(insert), {"t": tenant, "i": item, "w": wh, "d": "2026-12-01"})   # an open day: fine
            c.rollback()
        with pytest.raises(sa.exc.IntegrityError, match="ck_finance_settings_month_end"):
            c.execute(sa.text("UPDATE finance_settings SET closed_through = '2026-11-15'"))  # closes whole months only
        c.rollback()


def test_the_database_takes_only_exact_opposites_as_reversals(client, world):
    """Roadmap 0.2.6. The services post a reversal as the exact opposite of a posting, once; this is the backstop for
    code that does not. A stock movement or journal entry that is not the exact opposite of the one it reverses, is
    dated before it, reverses it a second time, or reverses a reversal, is refused."""
    stock_up(client, world)                                    # a receipt: two stock movements, one journal entry
    with engine.connect() as c:
        row = c.execute(sa.text("SELECT * FROM stock_ledger ORDER BY id LIMIT 1")).mappings().one()
        other_item = c.execute(sa.text("SELECT item_id FROM stock_ledger WHERE item_id <> :i LIMIT 1"),
                               {"i": row["item_id"]}).scalar()
    move = sa.text("INSERT INTO stock_ledger (tenant_id, item_id, warehouse_id, qty_delta, value_delta, ref_type, ref_id, "
                   "user_id, entry_date, created_at, reverses_id) VALUES (:t, :item, :wh, :q, :v, :rt, :ri, 1, :d, now(), :of)")
    exact = {"t": row["tenant_id"], "item": row["item_id"], "wh": row["warehouse_id"], "q": -row["qty_delta"],
             "v": -row["value_delta"], "rt": row["ref_type"], "ri": row["ref_id"], "d": row["entry_date"], "of": row["id"]}
    for wrong in ({"q": -row["qty_delta"] + 1}, {"v": -row["value_delta"] - 1}, {"item": other_item}, {"rt": "SO_SHIP"},
                  {"ri": row["ref_id"] + 1}):
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError,
                                                  match=rf"stock_ledger row reversing row {row['id']} is not its exact opposite"):
            c.execute(move, {**exact, **wrong})
    with engine.connect() as c, pytest.raises(sa.exc.DBAPIError,
                                              match=rf"stock_ledger row reversing row {row['id']} is dated before it"):
        c.execute(move, {**exact, "d": row["entry_date"] - timedelta(days=1)})
    with engine.begin() as c:
        c.execute(move, exact)
        reversal = c.execute(sa.text("SELECT id FROM stock_ledger WHERE reverses_id = :r"), {"r": row["id"]}).scalar()
    with engine.connect() as c, pytest.raises(sa.exc.IntegrityError, match="uq_stock_ledger_reverses_id"):
        c.execute(move, exact)                                 # never twice
    with engine.connect() as c, pytest.raises(sa.exc.DBAPIError,
                                              match=rf"stock_ledger row {reversal} is a reversal: a reversal cannot be reversed"):
        c.execute(move, {**exact, "q": row["qty_delta"], "v": row["value_delta"], "of": reversal})

    with engine.connect() as c:
        entry = c.execute(sa.text("SELECT * FROM journal_entries ORDER BY id LIMIT 1")).mappings().one()
        lines = c.execute(sa.text("SELECT account_id, debit, credit FROM journal_lines WHERE entry_id = :e"),
                          {"e": entry["id"]}).all()

    def reverse(of, swap=True, **change):
        """Inserts a journal entry reversing entry of with the original's lines, debit and credit swapped (or not)."""
        e = {"t": entry["tenant_id"], "rt": entry["ref_type"], "ri": entry["ref_id"], "d": entry["entry_date"], "of": of, **change}
        with engine.begin() as c:
            new = c.execute(sa.text("INSERT INTO journal_entries (tenant_id, ref_type, ref_id, memo, entry_date, created_at, "
                                    "reverses_id) VALUES (:t, :rt, :ri, '', :d, now(), :of) RETURNING id"), e).scalar()
            for account, debit, credit in lines:
                c.execute(sa.text("INSERT INTO journal_lines (tenant_id, entry_id, account_id, debit, credit) "
                                  "VALUES (:t, :e, :a, :dr, :cr)"),
                          {"t": entry["tenant_id"], "e": new, "a": account, "dr": credit if swap else debit,
                           "cr": debit if swap else credit})
        return new

    opposite = rf"journal entry \d+ is not the exact opposite of entry {entry['id']}"
    with pytest.raises(sa.exc.DBAPIError, match=opposite):
        reverse(entry["id"], swap=False)                      # checked when the transaction commits
    with pytest.raises(sa.exc.DBAPIError, match=rf"journal entry \d+ reverses entry {entry['id']} of another document"):
        reverse(entry["id"], ri=entry["ref_id"] + 1)
    with pytest.raises(sa.exc.DBAPIError, match=rf"journal entry \d+ reversing entry {entry['id']} is dated before it"):
        reverse(entry["id"], d=entry["entry_date"] - timedelta(days=1))
    first = reverse(entry["id"])
    with pytest.raises(sa.exc.IntegrityError, match="uq_journal_entries_reverses_id"):
        reverse(entry["id"])                                   # never twice
    with pytest.raises(sa.exc.DBAPIError, match=rf"journal entry {first} is a reversal: a reversal cannot be reversed"):
        reverse(first, swap=False)
