"""addresses

Roadmap 1.5: a GST tax invoice names the supplier's and the recipient's address (rule 46), so the company and each
partner get an optional postal address (at most 500 characters), which invoices freeze when made. Existing rows have
none; nothing to refuse.

Revision ID: c971c9c9199f
Revises: b7d78b168355
Create Date: 2026-12-17 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c971c9c9199f'
down_revision: Union[str, Sequence[str], None] = 'b7d78b168355'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("address", sa.String(500), nullable=True))
    op.add_column("partners", sa.Column("address", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("partners", "address")
    op.drop_column("tenants", "address")
