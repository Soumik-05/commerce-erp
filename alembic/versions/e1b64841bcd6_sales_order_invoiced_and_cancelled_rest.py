"""sales orders: invoiced amounts and a cancelled rest

Roadmap 1.5, invoices per shipment: so_lines.cancelled_qty (the unshipped rest of a partially shipped order, once
cancelled) and so_lines.invoiced_qty (what the line's invoices bill), sales_orders.invoiced (the sum of the order's
invoices: payments go up to it). CHECKs: shipped + cancelled <= qty and invoiced <= shipped (ck_so_lines_shipped,
replaced), paid between 0 and invoiced (ck_sales_orders_paid).

Existing data: invoiced_qty and invoiced from the invoices; nothing is cancelled yet. Refused, listed, with nothing
changed: an order paid less than 0 or more than its invoices, a line whose invoices bill more than its posted
shipments hold. The downgrade refuses while an order has a cancelled rest (the earlier schema cannot hold it).

Revision ID: e1b64841bcd6
Revises: d34e8007dbb1
Create Date: 2026-12-27 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e1b64841bcd6'
down_revision: Union[str, Sequence[str], None] = 'd34e8007dbb1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INVOICED = ("coalesce((SELECT sum(i.total) FROM invoices i WHERE i.tenant_id = so.tenant_id AND i.so_id = so.id), 0)")
BILLED = ("coalesce((SELECT sum(il.qty) FROM invoice_lines il WHERE il.tenant_id = l.tenant_id AND "
          "il.so_line_id = l.id), 0)")
LINES_CHECK = ("shipped_qty >= 0 AND cancelled_qty >= 0 AND shipped_qty + cancelled_qty <= qty AND invoiced_qty >= 0 "
               "AND invoiced_qty <= shipped_qty")


def upgrade() -> None:
    c = op.get_bind()
    problems = [f"{n} of company {t} is paid {p}, more than its invoices' {i}" if p > 0 else
                f"{n} of company {t} is paid {p}, less than 0"
                for t, n, p, i in c.execute(sa.text(
                    f"SELECT so.tenant_id, so.number, so.paid, {INVOICED} FROM sales_orders so WHERE so.paid < 0 OR "
                    f"so.paid > {INVOICED} ORDER BY so.tenant_id, so.id")).all()]
    problems += [f"line {i} of {n} of company {t}: its invoices bill {b}, more than its posted shipments' {s}"
                 for t, n, i, s, b in c.execute(sa.text(
                     f"SELECT l.tenant_id, so.number, l.id, l.shipped_qty, {BILLED} FROM so_lines l JOIN sales_orders so "
                     f"ON so.tenant_id = l.tenant_id AND so.id = l.so_id WHERE {BILLED} > l.shipped_qty "
                     "ORDER BY l.tenant_id, l.id")).all()]
    if problems:
        raise RuntimeError("sales orders whose invoiced amounts cannot be recorded: " + "; ".join(problems) +
                           ". Nothing was changed.")
    op.add_column('sales_orders', sa.Column('invoiced', sa.Numeric(precision=18, scale=2), server_default='0',
                                            nullable=False))
    op.add_column('so_lines', sa.Column('cancelled_qty', sa.Numeric(precision=18, scale=4), server_default='0',
                                        nullable=False))
    op.add_column('so_lines', sa.Column('invoiced_qty', sa.Numeric(precision=18, scale=4), server_default='0',
                                        nullable=False))
    c.execute(sa.text(f"UPDATE sales_orders so SET invoiced = {INVOICED} WHERE {INVOICED} <> 0"))
    c.execute(sa.text(f"UPDATE so_lines l SET invoiced_qty = {BILLED} WHERE {BILLED} <> 0"))
    op.drop_constraint('ck_so_lines_shipped', 'so_lines', type_='check')
    op.create_check_constraint('ck_so_lines_shipped', 'so_lines', LINES_CHECK)
    op.create_check_constraint('ck_sales_orders_paid', 'sales_orders', 'paid >= 0 AND paid <= invoiced')


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text(
        "SELECT DISTINCT so.tenant_id, so.id, so.number FROM sales_orders so JOIN so_lines l ON l.tenant_id = so.tenant_id "
        "AND l.so_id = so.id WHERE l.cancelled_qty <> 0 ORDER BY so.tenant_id, so.id")).all()
    if found:
        raise RuntimeError("sales orders with a cancelled rest, which the earlier schema cannot hold: " +
                           ", ".join(f"{n} of company {t}" for t, _, n in found) + ". Nothing was changed.")
    op.drop_constraint('ck_sales_orders_paid', 'sales_orders', type_='check')
    op.drop_constraint('ck_so_lines_shipped', 'so_lines', type_='check')
    op.create_check_constraint('ck_so_lines_shipped', 'so_lines', 'shipped_qty >= 0 AND shipped_qty <= qty')
    op.drop_column('so_lines', 'invoiced_qty')
    op.drop_column('so_lines', 'cancelled_qty')
    op.drop_column('sales_orders', 'invoiced')
