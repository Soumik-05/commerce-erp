"""gst on sales orders

Roadmap 1.4: every company gets the GST accounts (1401-1403 Input CGST, SGST/UTGST, IGST; 2101-2103 Output CGST,
SGST/UTGST, IGST). A sales order gets its place of supply (a GST state code), whether the supply is intra-state (CGST +
SGST) or inter-state (IGST), its price basis (exclusive of GST; inclusive comes with marketplaces, Phase 2) and its tax
mode; each line its HSN code, GST rate, taxable value and CGST, SGST and IGST, frozen when the order is made.

Existing orders are 'flat': their tax was computed at the company's flat rate on the order total and agreed with the
customer, so it stays as it is, their lines have no per-line tax, and invoicing one posts to 2100 as before. A row
written without a tax mode (by hand) is flat too (server default); the code writes 'line'. The company's flat rate
(tenants.gst_rate) goes: items carry their rates since the previous revision.

Refused, listed, with nothing changed: a company that already has one of the new account codes with another type. The
downgrade refuses (listing them) while any order has per-line tax, which the earlier schema cannot hold.

Revision ID: cd3fe082c42f
Revises: 06fe3e419b47
Create Date: 2026-12-17 01:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'cd3fe082c42f'
down_revision: Union[str, Sequence[str], None] = '06fe3e419b47'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACCOUNTS = [("1401", "Input CGST", "asset"), ("1402", "Input SGST/UTGST", "asset"), ("1403", "Input IGST", "asset"),
            ("2101", "Output CGST", "liability"), ("2102", "Output SGST/UTGST", "liability"),
            ("2103", "Output IGST", "liability")]
STATES = ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "13", "14", "15", "16", "17", "18",
          "19", "20", "21", "22", "23", "24", "26", "27", "29", "30", "31", "32", "33", "34", "35", "36", "37", "38",
          "97")
HSN_PATTERN = r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$"
IN_STATES = ", ".join(f"'{s}'" for s in STATES)
LINE_TAX = ("hsn_code", "gst_rate", "taxable_value", "cgst", "sgst", "igst")

CHECKS = [   # (table, name, condition)
    ("sales_orders", "ck_sales_orders_tax_mode", "tax_mode IN ('flat', 'line')"),
    ("sales_orders", "ck_sales_orders_price_basis", "price_basis IN ('exclusive', 'inclusive')"),
    ("sales_orders", "ck_sales_orders_supply", "supply IN ('intra', 'inter')"),
    ("sales_orders", "ck_sales_orders_place_of_supply", f"place_of_supply IN ({IN_STATES})"),
    ("sales_orders", "ck_sales_orders_gst", "(tax_mode = 'flat') = (place_of_supply IS NULL) AND "
                                            "(place_of_supply IS NULL) = (supply IS NULL)"),
    ("so_lines", "ck_so_lines_gst", "(gst_rate IS NULL) = (taxable_value IS NULL) AND (gst_rate IS NULL) = (cgst IS NULL) "
                                    "AND (gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL)"),
    ("so_lines", "ck_so_lines_gst_rate", "gst_rate >= 0 AND gst_rate <= 40"),
    ("so_lines", "ck_so_lines_gst_split", "cgst = sgst AND (cgst = 0 OR igst = 0) AND cgst >= 0 AND igst >= 0"),
    ("so_lines", "ck_so_lines_hsn_code", f"hsn_code ~ '{HSN_PATTERN}'"),
]


def upgrade() -> None:
    c = op.get_bind()
    clash = c.execute(sa.text(
        "SELECT a.tenant_id, a.code, a.type FROM accounts a JOIN (VALUES " +
        ", ".join(f"('{code}', '{typ}')" for code, _, typ in ACCOUNTS) +
        ") AS want(code, type) ON want.code = a.code WHERE a.type <> want.type ORDER BY a.tenant_id, a.code")).all()
    if clash:
        raise RuntimeError("accounts with a GST account's code and another type: " +
                           ", ".join(f"{code} ({typ}) of company {t}" for t, code, typ in clash) +
                           ". Nothing was changed: give them other codes (as the owner) and upgrade again.")
    for code, name, typ in ACCOUNTS:
        c.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) SELECT t.id, :code, :name, :type "
                          "FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.tenant_id = t.id "
                          "AND a.code = :code)"), {"code": code, "name": name, "type": typ})

    op.add_column("sales_orders", sa.Column("place_of_supply", sa.String(2), nullable=True))
    op.add_column("sales_orders", sa.Column("supply", sa.String(5), nullable=True))
    op.add_column("sales_orders", sa.Column("price_basis", sa.String(10), nullable=False, server_default="exclusive"))
    op.add_column("sales_orders", sa.Column("tax_mode", sa.String(4), nullable=False, server_default="flat"))
    op.add_column("so_lines", sa.Column("hsn_code", sa.String(8), nullable=True))
    op.add_column("so_lines", sa.Column("gst_rate", sa.Numeric(5, 2), nullable=True))
    for col in ("taxable_value", "cgst", "sgst", "igst"):
        op.add_column("so_lines", sa.Column(col, sa.Numeric(18, 2), nullable=True))
    for table, name, condition in CHECKS:
        op.create_check_constraint(name, table, condition)
    op.drop_column("tenants", "gst_rate")


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text("SELECT tenant_id, number FROM sales_orders WHERE tax_mode = 'line' "
                              "ORDER BY tenant_id, id")).all()
    if found:
        raise RuntimeError("sales orders with per-line GST: " + ", ".join(f"{n} of company {t}" for t, n in found) +
                           ". Nothing was changed: this revision's schema has only a flat rate per order.")
    op.add_column("tenants", sa.Column("gst_rate", sa.Numeric(5, 2), nullable=False, server_default="18"))
    op.alter_column("tenants", "gst_rate", server_default=None)
    for table, name, _ in reversed(CHECKS):
        op.drop_constraint(name, table, type_="check")
    for col in reversed(LINE_TAX):
        op.drop_column("so_lines", col)
    for col in ("tax_mode", "price_basis", "supply", "place_of_supply"):
        op.drop_column("sales_orders", col)
    # the accounts this migration added (code and name), unless something posted to them; a company's own account
    # that had one of these codes before stays
    c.execute(sa.text("DELETE FROM accounts a WHERE (a.code, a.name) IN (" +
                      ", ".join(f"('{code}', '{name}')" for code, name, _ in ACCOUNTS) +
                      ") AND NOT EXISTS (SELECT 1 FROM journal_lines l WHERE l.account_id = a.id)"))
