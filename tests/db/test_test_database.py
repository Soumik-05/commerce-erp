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
                  + ["trg_journal_balanced"])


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
