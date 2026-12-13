"""reversals: links on stock movements and journal entries

Roadmap 0.2.6. A posting is undone by new rows that are its exact opposite, never by changing it. stock_ledger and
journal_entries get reverses_id: the row or entry a reversal undoes, unique, so nothing is reversed twice.
journal_entries also get user_id, who posted it (null for entries made before this). Triggers refuse a reversal that is
not the exact opposite of what it reverses (a stock movement at once, a journal entry with its lines when the
transaction commits), that is dated before it, or that reverses a reversal. Adding nullable columns and constraints
writes no row: the append-only triggers stay as they are.

Revision ID: a8a40ab629f3
Revises: c1e9dd5886de
Create Date: 2026-12-14 00:54:53.955019

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a8a40ab629f3'
down_revision: Union[str, Sequence[str], None] = 'c1e9dd5886de'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECK_STOCK_REVERSAL = """
CREATE FUNCTION erp_check_stock_reversal() RETURNS trigger AS $$
DECLARE original stock_ledger;
BEGIN
  SELECT * INTO original FROM stock_ledger WHERE id = NEW.reverses_id;
  IF original.reverses_id IS NOT NULL THEN
    RAISE EXCEPTION 'stock_ledger row % is a reversal: a reversal cannot be reversed', original.id;
  END IF;
  IF original.id IS NULL OR NEW.tenant_id <> original.tenant_id OR NEW.item_id <> original.item_id
     OR NEW.warehouse_id <> original.warehouse_id OR NEW.ref_type <> original.ref_type OR NEW.ref_id <> original.ref_id
     OR NEW.qty_delta <> -original.qty_delta OR NEW.value_delta <> -original.value_delta THEN
    RAISE EXCEPTION 'stock_ledger row reversing row % is not its exact opposite', NEW.reverses_id;
  END IF;
  IF NEW.entry_date < original.entry_date THEN
    RAISE EXCEPTION 'stock_ledger row reversing row % is dated before it', NEW.reverses_id;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

# Deferred: a reversing entry and its lines are written in one transaction, so it is checked when that commits, for
# the entry and again for every line added to it.
CHECK_JOURNAL_REVERSAL = """
CREATE FUNCTION erp_check_journal_reversal() RETURNS trigger AS $$
DECLARE entry journal_entries; original journal_entries;
BEGIN
  IF TG_TABLE_NAME = 'journal_entries' THEN
    SELECT * INTO entry FROM journal_entries WHERE id = NEW.id;
  ELSE
    SELECT * INTO entry FROM journal_entries WHERE id = NEW.entry_id;
  END IF;
  IF entry.reverses_id IS NULL THEN
    RETURN NULL;
  END IF;
  SELECT * INTO original FROM journal_entries WHERE id = entry.reverses_id;
  IF original.reverses_id IS NOT NULL THEN
    RAISE EXCEPTION 'journal entry % is a reversal: a reversal cannot be reversed', original.id;
  END IF;
  IF entry.tenant_id <> original.tenant_id OR entry.ref_type <> original.ref_type OR entry.ref_id <> original.ref_id THEN
    RAISE EXCEPTION 'journal entry % reverses entry % of another document', entry.id, original.id;
  END IF;
  IF entry.entry_date < original.entry_date THEN
    RAISE EXCEPTION 'journal entry % reversing entry % is dated before it', entry.id, original.id;
  END IF;
  IF EXISTS ((SELECT account_id, sum(debit), sum(credit) FROM journal_lines WHERE entry_id = entry.id GROUP BY account_id
              EXCEPT
              SELECT account_id, sum(credit), sum(debit) FROM journal_lines WHERE entry_id = original.id GROUP BY account_id)
             UNION ALL
             (SELECT account_id, sum(credit), sum(debit) FROM journal_lines WHERE entry_id = original.id GROUP BY account_id
              EXCEPT
              SELECT account_id, sum(debit), sum(credit) FROM journal_lines WHERE entry_id = entry.id GROUP BY account_id))
  THEN
    RAISE EXCEPTION 'journal entry % is not the exact opposite of entry %', entry.id, original.id;
  END IF;
  RETURN NULL;
END $$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('stock_ledger', sa.Column('reverses_id', sa.Integer(), nullable=True))
    op.create_unique_constraint('uq_stock_ledger_tenant_id', 'stock_ledger', ['tenant_id', 'id'])
    op.create_unique_constraint('uq_stock_ledger_reverses_id', 'stock_ledger', ['reverses_id'])
    op.create_foreign_key('fk_stock_ledger_reverses_id', 'stock_ledger', 'stock_ledger',
                          ['tenant_id', 'reverses_id'], ['tenant_id', 'id'])
    op.add_column('journal_entries', sa.Column('user_id', sa.Integer(), nullable=True))
    op.add_column('journal_entries', sa.Column('reverses_id', sa.Integer(), nullable=True))
    op.create_unique_constraint('uq_journal_entries_reverses_id', 'journal_entries', ['reverses_id'])
    op.create_foreign_key('fk_journal_entries_reverses_id', 'journal_entries', 'journal_entries',
                          ['tenant_id', 'reverses_id'], ['tenant_id', 'id'])
    op.execute(CHECK_STOCK_REVERSAL)
    op.execute("CREATE TRIGGER trg_reversal_stock_ledger BEFORE INSERT ON stock_ledger FOR EACH ROW "
               "WHEN (NEW.reverses_id IS NOT NULL) EXECUTE FUNCTION erp_check_stock_reversal()")
    op.execute(CHECK_JOURNAL_REVERSAL)
    op.execute("CREATE CONSTRAINT TRIGGER trg_reversal_journal_entries AFTER INSERT ON journal_entries "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.reverses_id IS NOT NULL) "
               "EXECUTE FUNCTION erp_check_journal_reversal()")
    op.execute("CREATE CONSTRAINT TRIGGER trg_reversal_journal_lines AFTER INSERT ON journal_lines "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erp_check_journal_reversal()")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_reversal_journal_lines ON journal_lines")
    op.execute("DROP TRIGGER IF EXISTS trg_reversal_journal_entries ON journal_entries")
    op.execute("DROP FUNCTION IF EXISTS erp_check_journal_reversal()")
    op.execute("DROP TRIGGER IF EXISTS trg_reversal_stock_ledger ON stock_ledger")
    op.execute("DROP FUNCTION IF EXISTS erp_check_stock_reversal()")
    op.drop_constraint('fk_journal_entries_reverses_id', 'journal_entries', type_='foreignkey')
    op.drop_constraint('uq_journal_entries_reverses_id', 'journal_entries', type_='unique')
    op.drop_column('journal_entries', 'reverses_id')
    op.drop_column('journal_entries', 'user_id')
    op.drop_constraint('fk_stock_ledger_reverses_id', 'stock_ledger', type_='foreignkey')
    op.drop_constraint('uq_stock_ledger_reverses_id', 'stock_ledger', type_='unique')
    op.drop_constraint('uq_stock_ledger_tenant_id', 'stock_ledger', type_='unique')
    op.drop_column('stock_ledger', 'reverses_id')
