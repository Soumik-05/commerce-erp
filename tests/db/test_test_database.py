"""Risk R1: the suite runs on the real migrated schema. These tests prove that the database the API uses during a
test has the production triggers active, so code that edits the ledger or books an unbalanced entry fails in the
suite instead of first in production."""
from datetime import date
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

APPEND_ONLY = ("stock_ledger", "journal_entries", "journal_lines", "audit_log")
TRIGGERS = sorted([f"trg_{kind}_{t}" for t in APPEND_ONLY for kind in ("append_only", "no_truncate")]
                  + ["trg_journal_balanced", "trg_open_period_journal_entries", "trg_open_period_stock_ledger"])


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
        # the service refuses it ...
        with pytest.raises(DomainError, match="Unbalanced journal entry"):
            finance.post_journal(db, tenant_id, "TEST", 1, "", [("1200", Decimal("100"), Decimal("0")),
                                                                ("2000", Decimal("0"), Decimal("60"))],
                                 entry_date=date.today())
        # ... and the database refuses it at commit even when code bypasses the service
        entry = JournalEntry(tenant_id=tenant_id, ref_type="TEST", ref_id=1, memo="", entry_date=date.today())
        entry.lines += [JournalLine(account_id=accounts["1200"].id, debit=Decimal("100"), credit=Decimal("0")),
                        JournalLine(account_id=accounts["2000"].id, debit=Decimal("0"), credit=Decimal("60"))]
        db.add(entry)
        db.flush()  # the inserts themselves succeed: the balance check is deferred to commit
        with pytest.raises(sa.exc.DBAPIError, match=r"is unbalanced: debit 100\.00 <> credit 60\.00"):
            db.commit()
    with SessionLocal() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(JournalEntry)
                         .where(JournalEntry.ref_type == "TEST")) == 0


def test_rows_dated_in_a_closed_period_are_refused_by_the_database(client, world, books_at):
    """Roadmap 0.2.5. The service refuses such postings first (409); this is the backstop for code that bypasses it."""
    books_at("2026-12-13T06:30:00+00:00")
    stock_up(client, world)                                                  # dated 13 December
    assert client.post("/periods/2026-11/close", headers=world["h"]).status_code == 200
    with engine.connect() as c:
        tenant, item, wh = c.execute(sa.text("SELECT tenant_id, item_id, warehouse_id FROM stock_ledger LIMIT 1")).one()
        rows = {"journal_entries": "INSERT INTO journal_entries (tenant_id, ref_type, ref_id, memo, entry_date, created_at) "
                                   "VALUES (:t, 'MANUAL', 1, '', :d, now())",
                "stock_ledger": "INSERT INTO stock_ledger (tenant_id, item_id, warehouse_id, qty_delta, value_delta, "
                                "ref_type, ref_id, user_id, entry_date, created_at) VALUES (:t, :i, :w, 1, 1, 'MANUAL', 1, 1, :d, now())"}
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
