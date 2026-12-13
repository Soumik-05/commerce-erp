"""password reset tokens and password_changed_at

Roadmap 0.2.1. users gets uq_users_tenant_id (tenant_id, id), so that a row can point at a user of its own tenant with
a composite FK, and password_changed_at: a password reset sets it and every token issued before it stops working.
password_reset_tokens (owned by identity) keeps a SHA-256 of each emailed reset token, never the token. erp_app gets
SELECT, INSERT and UPDATE through the default privileges of db/roles.sql, and no DELETE.

Revision ID: 84944656753d
Revises: 88e67bebf3a9
Create Date: 2026-12-13 14:24:32.131327

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '84944656753d'
down_revision: Union[str, Sequence[str], None] = '88e67bebf3a9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # the unique key first: the composite FK below references it
    op.create_unique_constraint('uq_users_tenant_id', 'users', ['tenant_id', 'id'])
    op.add_column('users', sa.Column('password_changed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('password_reset_tokens',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['tenant_id', 'user_id'], ['users.tenant_id', 'users.id'], name='fk_password_reset_tokens_user_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    op.create_index('ix_password_reset_tokens_user', 'password_reset_tokens', ['tenant_id', 'user_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_password_reset_tokens_user', table_name='password_reset_tokens')
    op.drop_table('password_reset_tokens')
    op.drop_column('users', 'password_changed_at')
    op.drop_constraint('uq_users_tenant_id', 'users', type_='unique')
