"""company bill price limits

Roadmap 0.2.7. The price limits of a supplier bill line against its PO line: the unit price may differ by at most
bill_price_tolerance_pct percent, and the line's difference by at most bill_price_tolerance_amount; beyond either the
bill is held for approval. Every existing company gets the defaults, 2% and 500.00.

Revision ID: 04e004d68acb
Revises: 13ba909670a7
Create Date: 2026-12-14 02:14:34.782987

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '04e004d68acb'
down_revision: Union[str, Sequence[str], None] = '13ba909670a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('tenants', sa.Column('bill_price_tolerance_pct', sa.Numeric(precision=5, scale=2), server_default='2',
                                       nullable=False))
    op.add_column('tenants', sa.Column('bill_price_tolerance_amount', sa.Numeric(precision=18, scale=2),
                                       server_default='500', nullable=False))
    op.create_check_constraint('ck_tenants_bill_tolerance_pct', 'tenants', 'bill_price_tolerance_pct BETWEEN 0 AND 100')
    op.create_check_constraint('ck_tenants_bill_tolerance_amount', 'tenants', 'bill_price_tolerance_amount >= 0')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_tenants_bill_tolerance_amount', 'tenants', type_='check')
    op.drop_constraint('ck_tenants_bill_tolerance_pct', 'tenants', type_='check')
    op.drop_column('tenants', 'bill_price_tolerance_amount')
    op.drop_column('tenants', 'bill_price_tolerance_pct')
