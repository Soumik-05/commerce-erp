"""period close: closed_through and open-period triggers

Roadmap 0.2.5, period close. finance_settings.closed_through: the last day of the company's closed books (null:
nothing closed), always a month's last day (CHECK). Triggers on journal_entries and stock_ledger refuse a row dated on
or before it, whatever writes it: the backstop behind finance.posting_date(), which refuses such postings first (409)
and holds the settings row so a close cannot land in between.

Revision ID: c1e9dd5886de
Revises: 1a26208be42b
Create Date: 2026-12-13 22:43:44.464330

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c1e9dd5886de'
down_revision: Union[str, Sequence[str], None] = '1a26208be42b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DATED = ("journal_entries", "stock_ledger")
CHECK_OPEN_PERIOD = """
CREATE FUNCTION erp_check_open_period() RETURNS trigger AS $$
DECLARE closed date;
BEGIN
  SELECT closed_through INTO closed FROM finance_settings WHERE tenant_id = NEW.tenant_id;
  IF closed IS NOT NULL AND NEW.entry_date <= closed THEN
    RAISE EXCEPTION '% row dated % is in a closed period (the books are closed through %)',
      TG_TABLE_NAME, NEW.entry_date, closed;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('finance_settings', sa.Column('closed_through', sa.Date(), nullable=True))
    op.create_check_constraint('ck_finance_settings_month_end', 'finance_settings',
                               'closed_through IS NULL OR EXTRACT(DAY FROM closed_through + 1) = 1')
    op.execute(CHECK_OPEN_PERIOD)
    for t in DATED:
        op.execute(f"CREATE TRIGGER trg_open_period_{t} BEFORE INSERT ON {t} "
                   f"FOR EACH ROW EXECUTE FUNCTION erp_check_open_period()")


def downgrade() -> None:
    """Downgrade schema."""
    for t in DATED:
        op.execute(f"DROP TRIGGER IF EXISTS trg_open_period_{t} ON {t}")
    op.execute("DROP FUNCTION IF EXISTS erp_check_open_period()")
    op.drop_constraint('ck_finance_settings_month_end', 'finance_settings', type_='check')
    op.drop_column('finance_settings', 'closed_through')
