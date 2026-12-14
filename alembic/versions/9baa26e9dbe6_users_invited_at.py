"""users invited_at

Roadmap 0.2.8: an admin can invite a user by email (POST /users/invite). invited_at is when; the invitation is pending
until the user chooses a password with the emailed link (users.password_changed_at). Existing users were not invited.

Revision ID: 9baa26e9dbe6
Revises: 581317b3519f
Create Date: 2026-12-14 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9baa26e9dbe6'
down_revision: Union[str, Sequence[str], None] = '581317b3519f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("invited_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "invited_at")
