"""sales orders keep the customer's gstin

Roadmap 1.4 (GST summary): whether a sale is B2B or B2C, and to which GSTIN, is what the invoice said, so a sales order
keeps its customer's GSTIN as it was when the order was made (NULL: a consumer, B2C). Per-line orders made since the
previous revision get their customer's GSTIN now (it can only have changed in the minutes between); flat orders from
before 1.4 keep none (their tax is reported apart, unsplit). Nothing to refuse: the partners' GSTINs are valid already.

Revision ID: b7d78b168355
Revises: 421085c4a89c
Create Date: 2026-12-16 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7d78b168355'
down_revision: Union[str, Sequence[str], None] = '421085c4a89c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GSTIN_PATTERN = r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"


def upgrade() -> None:
    op.add_column("sales_orders", sa.Column("customer_gstin", sa.String(15), nullable=True))
    op.get_bind().execute(sa.text(
        "UPDATE sales_orders so SET customer_gstin = p.gstin FROM partners p "
        "WHERE p.tenant_id = so.tenant_id AND p.id = so.customer_id AND so.tax_mode = 'line'"))
    op.create_check_constraint("ck_sales_orders_customer_gstin", "sales_orders", f"customer_gstin ~ '{GSTIN_PATTERN}'")


def downgrade() -> None:
    op.drop_constraint("ck_sales_orders_customer_gstin", "sales_orders", type_="check")
    op.drop_column("sales_orders", "customer_gstin")
