"""sales orders can be partially shipped

Roadmap 1.3: an order with some of its lines' quantities shipped and some still to ship is 'partially_shipped', so
sales_orders.status gets that value in its CHECK. Adding a value refuses no row that was allowed before. A downgrade
would refuse partially shipped orders: it stops, listing them, and changes nothing.

Revision ID: 9285800a2d3d
Revises: f8f4a6ec807e
Create Date: 2026-12-16 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9285800a2d3d'
down_revision: Union[str, Sequence[str], None] = 'f8f4a6ec807e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BEFORE = ("draft", "confirmed", "shipped", "invoiced", "paid", "cancelled")
AFTER = ("draft", "confirmed", "partially_shipped", "shipped", "invoiced", "paid", "cancelled")


def _check(values) -> None:
    op.drop_constraint("ck_sales_orders_status", "sales_orders", type_="check")
    op.create_check_constraint("ck_sales_orders_status", "sales_orders",
                               "status IN (" + ", ".join(f"'{v}'" for v in values) + ")")


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    found = op.get_bind().execute(sa.text("SELECT tenant_id, number FROM sales_orders WHERE status = 'partially_shipped' "
                                          "ORDER BY tenant_id, id")).all()
    if found:
        raise RuntimeError("partially shipped sales orders: " + ", ".join(f"{n} of company {t}" for t, n in found) +
                           ". Nothing was changed: this revision's schema has no partially shipped status.")
    _check(BEFORE)
