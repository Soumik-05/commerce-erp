"""partner payment terms

Roadmap 0.2.7. partners.payment_terms_days (0-365, default 30, every existing partner included): a supplier bill is
due its bill date plus its supplier's payment terms, unless the bill gives a due date.

Revision ID: e5269474ee36
Revises: 04e004d68acb
Create Date: 2026-12-14 02:28:00.387320

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5269474ee36'
down_revision: Union[str, Sequence[str], None] = '04e004d68acb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('partners', sa.Column('payment_terms_days', sa.Integer(), server_default='30', nullable=False))
    op.create_check_constraint('ck_partners_payment_terms', 'partners', 'payment_terms_days BETWEEN 0 AND 365')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_partners_payment_terms', 'partners', type_='check')
    op.drop_column('partners', 'payment_terms_days')
