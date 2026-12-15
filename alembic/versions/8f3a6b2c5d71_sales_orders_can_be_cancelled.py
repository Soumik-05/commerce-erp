"""sales orders can be cancelled

Roadmap 1.2: a draft or confirmed sales order can be cancelled, so sales_orders.status gets the value 'cancelled' in
its CHECK. Adding a value refuses no row that was allowed before. A downgrade would refuse cancelled orders: it stops,
listing them, and changes nothing.

Revision ID: 8f3a6b2c5d71
Revises: 4c2d9e7a1b30
Create Date: 2026-12-16 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8f3a6b2c5d71'
down_revision: Union[str, Sequence[str], None] = '4c2d9e7a1b30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BEFORE = ("draft", "confirmed", "shipped", "invoiced", "paid")
AFTER = BEFORE + ("cancelled",)


def _check(values) -> None:
    op.drop_constraint("ck_sales_orders_status", "sales_orders", type_="check")
    op.create_check_constraint("ck_sales_orders_status", "sales_orders",
                               "status IN (" + ", ".join(f"'{v}'" for v in values) + ")")


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    found = op.get_bind().execute(sa.text("SELECT tenant_id, number FROM sales_orders WHERE status = 'cancelled' "
                                          "ORDER BY tenant_id, id")).all()
    if found:
        raise RuntimeError("cancelled sales orders: " + ", ".join(f"{n} of company {t}" for t, n in found) +
                           ". Nothing was changed: this revision's schema has no cancelled status.")
    _check(BEFORE)
