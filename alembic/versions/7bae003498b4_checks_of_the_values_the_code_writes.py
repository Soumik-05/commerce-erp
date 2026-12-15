"""checks of the values the code writes

R11 (b): every kind, account type, role, document status and ref_type column gets a CHECK listing the values the code
writes (the models' value lists, copied here so this migration never changes). A new value comes with a migration that
replaces its CHECK. Rows holding another value stop the migration first, listed, and nothing is changed.

Revision ID: 7bae003498b4
Revises: ac09ba72f674
Create Date: 2026-12-15 10:00:01.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7bae003498b4'
down_revision: Union[str, Sequence[str], None] = 'ac09ba72f674'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ALLOWED = [
    ("items", "kind", ("raw", "finished")),
    ("partners", "kind", ("vendor", "customer")),
    ("accounts", "type", ("asset", "liability", "equity", "income", "expense")),
    ("users", "role", ("admin", "purchaser", "approver", "warehouse", "sales", "accountant")),
    ("purchase_orders", "status", ("draft", "approved", "partially_received", "received", "rejected", "cancelled")),
    ("production_orders", "status", ("draft", "released", "completed")),
    ("sales_orders", "status", ("draft", "confirmed", "shipped", "invoiced", "paid")),
    ("journal_entries", "ref_type", ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE",
                                     "PAYMENT")),
    ("stock_ledger", "ref_type", ("OPENING", "PO_RECEIPT", "MO_CONSUME", "MO_OUTPUT", "SO_SHIP")),
]


def upgrade() -> None:
    c = op.get_bind()
    found = []
    for table, column, values in ALLOWED:
        other = sa.text(f"SELECT {column}, count(*) FROM {table} WHERE {column} NOT IN :values GROUP BY 1 ORDER BY 1"
                        ).bindparams(sa.bindparam("values", expanding=True))
        found += [f"{table}.{column} '{v}' ({n} row{'' if n == 1 else 's'})"
                  for v, n in c.execute(other, {"values": list(values)})]
    if found:
        raise RuntimeError(
            "values the code does not write: " + ", ".join(found) + ". Nothing was changed: change them to values the "
            "code writes (journal entries and stock movements are append-only: find out who wrote them), or add a "
            "value to its CHECK with a migration (docs/risks_register.md, R11).")
    for table, column, values in ALLOWED:
        listed = ", ".join(f"'{v}'" for v in values)
        op.create_check_constraint(f"ck_{table}_{column}", table, f"{column} IN ({listed})")


def downgrade() -> None:
    for table, column, _ in reversed(ALLOWED):
        op.drop_constraint(f"ck_{table}_{column}", table, type_="check")
