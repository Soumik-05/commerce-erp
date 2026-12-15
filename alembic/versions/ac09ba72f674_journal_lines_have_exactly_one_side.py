"""journal lines have exactly one side

R11 (a): a journal line carries a debit or a credit, never both and never neither: post_journal leaves zero lines out
and writes each line on one side. Lines that break this were not written by the code, and journal lines are
append-only, so the migration lists their entries and stops, changing nothing.

Revision ID: ac09ba72f674
Revises: 9baa26e9dbe6
Create Date: 2026-12-15 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ac09ba72f674'
down_revision: Union[str, Sequence[str], None] = '9baa26e9dbe6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bad = op.get_bind().execute(sa.text(
        "SELECT DISTINCT entry_id FROM journal_lines WHERE (debit = 0) = (credit = 0) ORDER BY entry_id")).scalars().all()
    if bad:
        shown = ", ".join(str(i) for i in bad[:20]) + (f" and {len(bad) - 20} more" if len(bad) > 20 else "")
        one = len(bad) == 1
        raise RuntimeError(
            f"journal entr{'y' if one else 'ies'} {shown} {'has' if one else 'have'} a line with both a debit and a "
            "credit, or with neither. The code never writes one and journal lines are append-only, so nothing was "
            "changed: find out who wrote them (docs/risks_register.md, R11).")
    op.create_check_constraint("ck_journal_lines_one_side", "journal_lines", "(debit = 0) <> (credit = 0)")


def downgrade() -> None:
    op.drop_constraint("ck_journal_lines_one_side", "journal_lines", type_="check")
