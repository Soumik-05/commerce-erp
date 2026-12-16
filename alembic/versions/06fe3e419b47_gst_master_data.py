"""gst master data

Roadmap 1.4: items get their GST rate (0 to 40 %, required) and HSN code (4, 6 or 8 digits, optional); the company
its GSTIN and GST state; customers and suppliers a GST state, and their GSTIN is checked.

Existing rows: every item gets its company's flat rate (tenants.gst_rate), so new orders of old items charge what they
charged before, and no HSN. A partner's GSTIN is trimmed, upper-cased and stripped of spaces (the same identifier as
typed), a blank one becomes NULL, and a valid one gives the partner its state (its first two digits); partners without
a GSTIN have no state until someone sets it. Companies have no GSTIN yet: they set it in the company settings before
their next sales order or supplier bill.

Refused, listed, with nothing changed: a company whose flat rate is outside 0 to 40, and any GSTIN that is not valid
after normalising (format, state code or check character). The GSTIN rules and state codes are copied here from
app.core.gst so this migration never changes.

Revision ID: 06fe3e419b47
Revises: 9285800a2d3d
Create Date: 2026-12-16 23:00:00.000000

"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '06fe3e419b47'
down_revision: Union[str, Sequence[str], None] = '9285800a2d3d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATES = ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "13", "14", "15", "16", "17", "18",
          "19", "20", "21", "22", "23", "24", "26", "27", "29", "30", "31", "32", "33", "34", "35", "36", "37", "38",
          "97")
GSTIN_PATTERN = r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"
HSN_PATTERN = r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$"
CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
IN_STATES = ", ".join(f"'{s}'" for s in STATES)

CHECKS = [   # (table, name, condition)
    ("items", "ck_items_gst_rate", "gst_rate >= 0 AND gst_rate <= 40"),
    ("items", "ck_items_hsn_code", f"hsn_code ~ '{HSN_PATTERN}'"),
    ("tenants", "ck_tenants_gst_state_code", f"gst_state_code IN ({IN_STATES})"),
    ("tenants", "ck_tenants_gstin", f"gstin ~ '{GSTIN_PATTERN}'"),
    ("tenants", "ck_tenants_gstin_state", "(gstin IS NULL) = (gst_state_code IS NULL) AND "
                                          "(gstin IS NULL OR gst_state_code = substr(gstin, 1, 2))"),
    ("partners", "ck_partners_state_code", f"state_code IN ({IN_STATES})"),
    ("partners", "ck_partners_gstin", f"gstin ~ '{GSTIN_PATTERN}'"),
    ("partners", "ck_partners_gstin_state", "gstin IS NULL OR state_code = substr(gstin, 1, 2)"),
]


def _normalise(raw: str | None) -> str | None:
    s = re.sub(r"\s+", "", raw or "").upper()
    return s or None


def _problem(g: str) -> str | None:
    if len(g) != 15:
        return "A GSTIN has 15 characters"
    if not re.match(GSTIN_PATTERN, g):
        return "This is not a GSTIN"
    if g[:2] not in STATES:
        return "This GSTIN's state code is not valid"
    total = 0
    for i, ch in enumerate(g[:14]):
        product = CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    if CHARS[(36 - total % 36) % 36] != g[14]:
        return "This GSTIN's check character is wrong"
    return None


def upgrade() -> None:
    c = op.get_bind()
    problems = []
    rates = c.execute(sa.text("SELECT id, gst_rate FROM tenants WHERE gst_rate < 0 OR gst_rate > 40 ORDER BY id")).all()
    if rates:
        problems.append("flat GST rate outside 0 to 40: " + ", ".join(f"company {t} ({r})" for t, r in rates))
    partners = c.execute(sa.text("SELECT id, tenant_id, name, gstin FROM partners WHERE gstin IS NOT NULL ORDER BY id")).all()
    normalised, bad = {}, []
    for pid, tenant, name, raw in partners:
        g = _normalise(raw)
        problem = _problem(g) if g else None
        if problem:
            bad.append(f"partner {pid} '{name}' of company {tenant}: '{raw}' ({problem})")
        normalised[pid] = g
    if bad:
        problems.append("GSTINs that are not valid: " + "; ".join(bad))
    if problems:
        raise RuntimeError(". ".join(problems) + ". Nothing was changed: correct them (as the owner) and upgrade again.")

    op.add_column("items", sa.Column("gst_rate", sa.Numeric(5, 2), nullable=True))
    op.add_column("items", sa.Column("hsn_code", sa.String(8), nullable=True))
    c.execute(sa.text("UPDATE items SET gst_rate = t.gst_rate FROM tenants t WHERE t.id = items.tenant_id"))
    op.alter_column("items", "gst_rate", nullable=False)

    op.add_column("tenants", sa.Column("gstin", sa.String(15), nullable=True))
    op.add_column("tenants", sa.Column("gst_state_code", sa.String(2), nullable=True))

    op.add_column("partners", sa.Column("state_code", sa.String(2), nullable=True))
    for pid, g in normalised.items():
        c.execute(sa.text("UPDATE partners SET gstin = :g, state_code = :s WHERE id = :i"),
                  {"g": g, "s": g[:2] if g else None, "i": pid})
    op.alter_column("partners", "gstin", type_=sa.String(15), existing_type=sa.String(20), existing_nullable=True)

    for table, name, condition in CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    for table, name, _ in reversed(CHECKS):
        op.drop_constraint(name, table, type_="check")
    op.alter_column("partners", "gstin", type_=sa.String(20), existing_type=sa.String(15), existing_nullable=True)
    op.drop_column("partners", "state_code")
    op.drop_column("tenants", "gst_state_code")
    op.drop_column("tenants", "gstin")
    op.drop_column("items", "hsn_code")
    op.drop_column("items", "gst_rate")
