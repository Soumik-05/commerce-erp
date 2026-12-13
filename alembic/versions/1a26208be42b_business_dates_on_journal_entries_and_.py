"""business dates on journal entries and stock movements

Roadmap 0.2.5, first part. journal_entries.entry_date and stock_ledger.entry_date: the business (posting) date, the
company's own date, kept apart from the UTC timestamp created_at. finance_settings (owned by finance): one row per
company, its time zone (Asia/Kolkata unless changed), created here for every existing company.

Existing rows get the date in India of their created_at (every company's time zone here). Both tables are append-only
and their triggers refuse UPDATE, so the dates are not written by an UPDATE: the column is added as a stored generated
column, which PostgreSQL fills while it rewrites the table (no row trigger fires), and then made a plain column. The
triggers stay enabled throughout. erp_app gets SELECT, INSERT and UPDATE on finance_settings through the default
privileges of db/roles.sql, and no DELETE.

Revision ID: 1a26208be42b
Revises: df6df6e1017d
Create Date: 2026-12-13 20:46:53.601410

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1a26208be42b'
down_revision: Union[str, Sequence[str], None] = 'df6df6e1017d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DATED = ("journal_entries", "stock_ledger")
ZONE = "Asia/Kolkata"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('finance_settings',
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('timezone', sa.String(length=64), server_default=ZONE, nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('tenant_id')
    )
    op.execute("INSERT INTO finance_settings (tenant_id) SELECT id FROM tenants")
    for table in DATED:
        op.execute(f"ALTER TABLE {table} ADD COLUMN entry_date date "
                   f"GENERATED ALWAYS AS ((created_at AT TIME ZONE '{ZONE}')::date) STORED")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN entry_date DROP EXPRESSION")
        op.alter_column(table, 'entry_date', nullable=False)
    op.create_index('ix_journal_entries_date', 'journal_entries', ['tenant_id', 'entry_date'], unique=False)
    op.drop_index('ix_ledger_item', table_name='stock_ledger')
    op.create_index('ix_ledger_item', 'stock_ledger', ['tenant_id', 'item_id', 'warehouse_id', 'entry_date'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_ledger_item', table_name='stock_ledger')
    op.create_index('ix_ledger_item', 'stock_ledger', ['tenant_id', 'item_id', 'warehouse_id'], unique=False)
    op.drop_index('ix_journal_entries_date', table_name='journal_entries')
    for table in DATED:
        op.drop_column(table, 'entry_date')
    op.drop_table('finance_settings')
