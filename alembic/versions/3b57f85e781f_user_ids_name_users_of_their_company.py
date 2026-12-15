"""user ids name users of their company

R11 (c): every column holding who did something gets the composite foreign key (tenant_id, column) ->
users(tenant_id, id), so it names a user of the same company (a null approved_by or journal user_id, as before 0.2.6,
stays allowed), and audit_log.tenant_id names a company. Rows that break this stop the migration first, counted, and
nothing is changed.

Revision ID: 3b57f85e781f
Revises: 7bae003498b4
Create Date: 2026-12-15 10:00:02.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3b57f85e781f'
down_revision: Union[str, Sequence[str], None] = '7bae003498b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

USER_KEYS = [("purchase_orders", "created_by"), ("purchase_orders", "approved_by"), ("goods_receipts", "created_by"),
             ("supplier_bills", "created_by"), ("supplier_bills", "approved_by"), ("journal_entries", "user_id"),
             ("stock_ledger", "user_id"), ("idempotency_keys", "user_id"), ("audit_log", "user_id")]


def upgrade() -> None:
    c = op.get_bind()
    found = []
    for table, column in USER_KEYS:
        n = c.execute(sa.text(f"SELECT count(*) FROM {table} x WHERE x.{column} IS NOT NULL AND NOT EXISTS "
                              f"(SELECT 1 FROM users u WHERE u.tenant_id = x.tenant_id AND u.id = x.{column})")).scalar()
        if n:
            found.append(f"{table}.{column} ({n} row{'' if n == 1 else 's'})")
    homeless = c.execute(sa.text("SELECT count(*) FROM audit_log a WHERE NOT EXISTS "
                                 "(SELECT 1 FROM tenants t WHERE t.id = a.tenant_id)")).scalar()
    problems = (["rows naming a user who is not a user of their company: " + ", ".join(found)] if found else []) + (
        [f"audit rows of a company that does not exist: {homeless}"] if homeless else [])
    if problems:
        raise RuntimeError("; ".join(problems) + ". Nothing was changed: the code only records users of the company "
                           "(docs/risks_register.md, R11).")
    for table, column in USER_KEYS:
        op.create_foreign_key(f"fk_{table}_{column}", table, "users", ["tenant_id", column], ["tenant_id", "id"])
    op.create_foreign_key("fk_audit_log_tenant_id", "audit_log", "tenants", ["tenant_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint("fk_audit_log_tenant_id", "audit_log", type_="foreignkey")
    for table, column in reversed(USER_KEYS):
        op.drop_constraint(f"fk_{table}_{column}", table, type_="foreignkey")
