"""goods receipts

Roadmap 0.2.6. Every receipt against a PO is recorded (goods_receipts, with its lines in goods_receipt_lines): where
and when it was received, its value, its journal entry and, per line, the stock movement that received it, so one
receipt can be reversed exactly. Receipts made before this have no record and are not reversed. po_lines gets the
(tenant_id, id) key the lines' composite foreign key needs.

Revision ID: 13ba909670a7
Revises: a8a40ab629f3
Create Date: 2026-12-14 01:27:31.665548

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '13ba909670a7'
down_revision: Union[str, Sequence[str], None] = 'a8a40ab629f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_unique_constraint('uq_po_lines_tenant_id', 'po_lines', ['tenant_id', 'id'])
    op.create_table(
        'goods_receipts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('po_id', sa.Integer(), nullable=False),
        sa.Column('warehouse_id', sa.Integer(), nullable=False),
        sa.Column('entry_date', sa.Date(), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('entry_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_goods_receipts_status'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.id'],
                                name='fk_goods_receipts_po_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'warehouse_id'], ['warehouses.tenant_id', 'warehouses.id'],
                                name='fk_goods_receipts_warehouse_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'],
                                name='fk_goods_receipts_entry_id'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'id', name='uq_goods_receipts_tenant_id'),
        sa.UniqueConstraint('tenant_id', 'number'),
    )
    op.create_index('ix_goods_receipts_po', 'goods_receipts', ['tenant_id', 'po_id'])
    op.create_table(
        'goods_receipt_lines',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('receipt_id', sa.Integer(), nullable=False),
        sa.Column('po_line_id', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.Integer(), nullable=False),
        sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('ledger_id', sa.Integer(), nullable=False),
        sa.CheckConstraint('qty > 0', name='ck_goods_receipt_lines_qty'),
        sa.ForeignKeyConstraint(['tenant_id', 'receipt_id'], ['goods_receipts.tenant_id', 'goods_receipts.id'],
                                name='fk_goods_receipt_lines_receipt_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'po_line_id'], ['po_lines.tenant_id', 'po_lines.id'],
                                name='fk_goods_receipt_lines_po_line_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'],
                                name='fk_goods_receipt_lines_item_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'ledger_id'], ['stock_ledger.tenant_id', 'stock_ledger.id'],
                                name='fk_goods_receipt_lines_ledger_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_goods_receipt_lines_receipt', 'goods_receipt_lines', ['receipt_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_goods_receipt_lines_receipt', table_name='goods_receipt_lines')
    op.drop_table('goods_receipt_lines')
    op.drop_index('ix_goods_receipts_po', table_name='goods_receipts')
    op.drop_table('goods_receipts')
    op.drop_constraint('uq_po_lines_tenant_id', 'po_lines', type_='unique')
