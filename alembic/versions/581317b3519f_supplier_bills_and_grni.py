"""supplier bills and grni

Roadmap 0.2.7. Accounts payable moves from the receipt to the supplier bill: from now on a receipt posts Dr Inventory /
Cr 2200 Goods Received Not Invoiced, and a bill against received PO lines (supplier_bills, supplier_bill_lines) posts
Dr GRNI / Cr AP with the difference to 5100 Purchase Price Variance; supplier payments go up to the billed, unpaid
amount (purchase_orders.billed - paid).

Cut-over, without editing a posted entry: receipts posted before this credited AP, so they are counted as billed at
their received value (po_lines.billed_qty = received_qty, purchase_orders.billed = the value received per the stock
ledger, goods_receipts.payable_at_receipt): they stay payable as before and their quantity cannot be billed. The
migration refuses to run if a PO is paid above its received value (a payment the old rules never allowed). Every
company gets the accounts 2200 and 5100.

Revision ID: 581317b3519f
Revises: e5269474ee36
Create Date: 2026-12-14 03:02:10.618211

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '581317b3519f'
down_revision: Union[str, Sequence[str], None] = 'e5269474ee36'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LIVE_BILL = "status IN ('held', 'posted')"
# Everything received so far counts as billed (tests/procurement/test_supplier_bills.py runs these too).
CUT_OVER = [
    "UPDATE po_lines SET billed_qty = received_qty",
    "UPDATE purchase_orders SET billed = COALESCE((SELECT SUM(s.value_delta) FROM stock_ledger s "
    "WHERE s.tenant_id = purchase_orders.tenant_id AND s.ref_type = 'PO_RECEIPT' AND s.ref_id = purchase_orders.id), 0)",
    "UPDATE goods_receipts SET payable_at_receipt = true",
]
ACCOUNTS = [("2200", "Goods Received Not Invoiced", "liability"), ("5100", "Purchase Price Variance", "expense")]


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('po_lines', sa.Column('billed_qty', sa.Numeric(precision=18, scale=4), server_default='0', nullable=False))
    op.add_column('purchase_orders', sa.Column('billed', sa.Numeric(precision=18, scale=2), server_default='0',
                                               nullable=False))
    op.add_column('goods_receipts', sa.Column('payable_at_receipt', sa.Boolean(), server_default=sa.text('false'),
                                              nullable=False))
    for statement in CUT_OVER:
        op.execute(statement)
    over = op.get_bind().execute(sa.text("SELECT number FROM purchase_orders WHERE paid > billed ORDER BY id")).scalars().all()
    if over:
        raise RuntimeError(f"{', '.join(over)} {'is' if len(over) == 1 else 'are'} paid above its received value: "
                           "correct the payments before this migration")
    op.create_check_constraint('ck_po_lines_billed', 'po_lines', 'billed_qty >= 0 AND billed_qty <= received_qty')
    op.create_check_constraint('ck_purchase_orders_paid', 'purchase_orders', 'paid >= 0 AND paid <= billed')
    for code, name, type_ in ACCOUNTS:
        op.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) SELECT t.id, :code, :name, :type FROM "
                           "tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.tenant_id = t.id AND a.code = :code)")
                   .bindparams(code=code, name=name, type=type_))
    op.create_table(
        'supplier_bills',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('po_id', sa.Integer(), nullable=False),
        sa.Column('vendor_id', sa.Integer(), nullable=False),
        sa.Column('vendor_ref', sa.String(length=50), nullable=False),
        sa.Column('vendor_ref_key', sa.String(length=150), nullable=False),
        sa.Column('bill_date', sa.Date(), nullable=False),
        sa.Column('due_date', sa.Date(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('variance', sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column('entry_id', sa.Integer(), nullable=True),
        sa.Column('entry_date', sa.Date(), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=False),
        sa.Column('approved_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('held', 'posted', 'rejected', 'reversed')", name='ck_supplier_bills_status'),
        sa.CheckConstraint('due_date >= bill_date', name='ck_supplier_bills_due_date'),
        sa.CheckConstraint("(entry_id IS NULL) = (status IN ('held', 'rejected'))", name='ck_supplier_bills_entry'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.id'],
                                name='fk_supplier_bills_po_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['partners.tenant_id', 'partners.id'],
                                name='fk_supplier_bills_vendor_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'],
                                name='fk_supplier_bills_entry_id'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'id', name='uq_supplier_bills_tenant_id'),
        sa.UniqueConstraint('tenant_id', 'number'),
    )
    op.create_index('ix_supplier_bills_po', 'supplier_bills', ['tenant_id', 'po_id'])
    op.create_index('ux_supplier_bills_vendor_ref', 'supplier_bills', ['tenant_id', 'vendor_id', 'vendor_ref_key'],
                    unique=True, postgresql_where=sa.text(LIVE_BILL), sqlite_where=sa.text(LIVE_BILL))
    op.create_table(
        'supplier_bill_lines',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('bill_id', sa.Integer(), nullable=False),
        sa.Column('po_line_id', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.Integer(), nullable=False),
        sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('unit_price', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('grni_value', sa.Numeric(precision=18, scale=2), nullable=True),
        sa.Column('held_for', sa.String(length=40), nullable=True),
        sa.CheckConstraint('qty > 0', name='ck_supplier_bill_lines_qty'),
        sa.CheckConstraint('unit_price >= 0', name='ck_supplier_bill_lines_price'),
        sa.ForeignKeyConstraint(['tenant_id', 'bill_id'], ['supplier_bills.tenant_id', 'supplier_bills.id'],
                                name='fk_supplier_bill_lines_bill_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'po_line_id'], ['po_lines.tenant_id', 'po_lines.id'],
                                name='fk_supplier_bill_lines_po_line_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'],
                                name='fk_supplier_bill_lines_item_id'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('bill_id', 'po_line_id'),
    )
    op.create_index('ix_supplier_bill_lines_po_line', 'supplier_bill_lines', ['tenant_id', 'po_line_id'])


def downgrade() -> None:
    """Downgrade schema. The accounts stay if any entry uses them."""
    op.drop_index('ix_supplier_bill_lines_po_line', table_name='supplier_bill_lines')
    op.drop_table('supplier_bill_lines')
    op.drop_index('ux_supplier_bills_vendor_ref', table_name='supplier_bills')
    op.drop_index('ix_supplier_bills_po', table_name='supplier_bills')
    op.drop_table('supplier_bills')
    op.execute("DELETE FROM accounts a WHERE a.code IN ('2200', '5100') AND NOT EXISTS "
               "(SELECT 1 FROM journal_lines l WHERE l.tenant_id = a.tenant_id AND l.account_id = a.id)")
    op.drop_constraint('ck_purchase_orders_paid', 'purchase_orders', type_='check')
    op.drop_constraint('ck_po_lines_billed', 'po_lines', type_='check')
    op.drop_column('goods_receipts', 'payable_at_receipt')
    op.drop_column('purchase_orders', 'billed')
    op.drop_column('po_lines', 'billed_qty')
