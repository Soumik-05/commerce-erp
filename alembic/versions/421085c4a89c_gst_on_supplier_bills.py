"""gst on supplier bills

Roadmap 1.4: a supplier bill carries GST per line: the rate on the supplier's invoice (default the item's, 0 for an
unregistered supplier), the HSN code, and CGST + SGST or IGST against the company's state; the bill its net total, its
tax total and whether the supply was intra- or inter-state. `value` stays what is owed (net + tax), so payables,
payments and the PO's billed amount keep their meaning; the price variance compares net amounts only.

Existing bills carried no GST: net_total = value, tax_total = 0, no supply, lines without tax. Nothing to refuse. The
downgrade refuses (listing them) while a bill has GST, which the earlier schema cannot hold.

Revision ID: 421085c4a89c
Revises: cd3fe082c42f
Create Date: 2026-12-17 03:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '421085c4a89c'
down_revision: Union[str, Sequence[str], None] = 'cd3fe082c42f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

HSN_PATTERN = r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$"
CHECKS = [   # (table, name, condition)
    ("supplier_bills", "ck_supplier_bills_supply", "supply IN ('intra', 'inter')"),
    ("supplier_bills", "ck_supplier_bills_gross", "value = net_total + tax_total AND tax_total >= 0"),
    ("supplier_bill_lines", "ck_supplier_bill_lines_gst", "(gst_rate IS NULL) = (cgst IS NULL) AND "
                                                          "(gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL)"),
    ("supplier_bill_lines", "ck_supplier_bill_lines_gst_rate", "gst_rate >= 0 AND gst_rate <= 40"),
    ("supplier_bill_lines", "ck_supplier_bill_lines_gst_split", "cgst = sgst AND (cgst = 0 OR igst = 0) AND cgst >= 0 "
                                                                "AND igst >= 0"),
    ("supplier_bill_lines", "ck_supplier_bill_lines_hsn_code", f"hsn_code ~ '{HSN_PATTERN}'"),
]


def upgrade() -> None:
    op.add_column("supplier_bills", sa.Column("net_total", sa.Numeric(18, 2), nullable=True))
    op.add_column("supplier_bills", sa.Column("tax_total", sa.Numeric(18, 2), nullable=False, server_default="0"))
    op.add_column("supplier_bills", sa.Column("supply", sa.String(5), nullable=True))
    op.get_bind().execute(sa.text("UPDATE supplier_bills SET net_total = value"))
    op.alter_column("supplier_bills", "net_total", nullable=False)
    op.add_column("supplier_bill_lines", sa.Column("hsn_code", sa.String(8), nullable=True))
    op.add_column("supplier_bill_lines", sa.Column("gst_rate", sa.Numeric(5, 2), nullable=True))
    for col in ("cgst", "sgst", "igst"):
        op.add_column("supplier_bill_lines", sa.Column(col, sa.Numeric(18, 2), nullable=True))
    for table, name, condition in CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    found = op.get_bind().execute(sa.text("SELECT tenant_id, number FROM supplier_bills WHERE tax_total <> 0 OR supply "
                                          "IS NOT NULL ORDER BY tenant_id, id")).all()
    if found:
        raise RuntimeError("supplier bills with GST: " + ", ".join(f"{n} of company {t}" for t, n in found) +
                           ". Nothing was changed: this revision's schema has no GST on bills.")
    for table, name, _ in reversed(CHECKS):
        op.drop_constraint(name, table, type_="check")
    for col in ("igst", "sgst", "cgst", "gst_rate", "hsn_code"):
        op.drop_column("supplier_bill_lines", col)
    for col in ("supply", "tax_total", "net_total"):
        op.drop_column("supplier_bills", col)
