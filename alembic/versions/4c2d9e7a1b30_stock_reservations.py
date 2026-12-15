"""stock reservations

Roadmap 1.1. Inventory keeps stock_reservations, an append-only ledger of stock held for a document's line at a
warehouse (RESERVE adds, RELEASE and CONSUME take away), and stock_balances.reserved, its sum per item and warehouse,
between 0 and what is on hand (ck_stock_reserved). A trigger refuses a row that would take one line's reservation below
0; the append-only triggers refuse any change to a row.

Orders confirmed before this get their reservation, one row per line, by the user who confirmed the order (its latest
"confirm" audit row) or, with none recorded, who created it ("create"). The migration first lists what it cannot
reserve: an item and warehouse where confirmed orders need more than is on hand, and confirmed orders with neither audit
row. Then it stops, and nothing is changed.

Revision ID: 4c2d9e7a1b30
Revises: 3b57f85e781f
Create Date: 2026-12-16 02:07:13.245009

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4c2d9e7a1b30'
down_revision: Union[str, Sequence[str], None] = '3b57f85e781f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# A line's reservation is its rows' sum for that item and warehouse; one that takes it below 0 is refused. The document
# row is locked first by every writer, so two rows of one line are never written at the same moment.
NOT_NEGATIVE = """
CREATE FUNCTION erp_check_reservation_not_negative() RETURNS trigger AS $$
DECLARE held numeric;
BEGIN
  IF NEW.qty_delta < 0 THEN
    SELECT coalesce(sum(qty_delta), 0) INTO held FROM stock_reservations
     WHERE tenant_id = NEW.tenant_id AND ref_type = NEW.ref_type AND ref_id = NEW.ref_id AND line_id = NEW.line_id
       AND item_id = NEW.item_id AND warehouse_id = NEW.warehouse_id;
    IF held + NEW.qty_delta < 0 THEN
      RAISE EXCEPTION 'the reservation of % % line % would go below 0 (% held, % taken)',
        NEW.ref_type, NEW.ref_id, NEW.line_id, held, -NEW.qty_delta;
    END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

CONFIRMED_LINES = """
FROM sales_orders so JOIN so_lines l ON l.tenant_id = so.tenant_id AND l.so_id = so.id
WHERE so.status = 'confirmed'
"""

# Who reserved: the latest user to confirm the order, else its creator (the audit log; sales_orders has no author).
AUTHOR = """(SELECT a.user_id FROM audit_log a WHERE a.tenant_id = so.tenant_id AND a.entity = 'sales_order'
             AND a.entity_id = so.id AND a.action IN ('confirm', 'create')
             ORDER BY a.action = 'confirm' DESC, a.id DESC LIMIT 1)"""


def problems(c) -> list[str]:
    short = c.execute(sa.text("""
        SELECT so.tenant_id, l.item_id, so.warehouse_id, coalesce(max(b.qty), 0), sum(l.qty),
               string_agg(DISTINCT so.number, ', ' ORDER BY so.number)
        FROM sales_orders so JOIN so_lines l ON l.tenant_id = so.tenant_id AND l.so_id = so.id
        LEFT JOIN stock_balances b ON b.tenant_id = so.tenant_id AND b.item_id = l.item_id
                                  AND b.warehouse_id = so.warehouse_id
        WHERE so.status = 'confirmed'
        GROUP BY so.tenant_id, l.item_id, so.warehouse_id HAVING sum(l.qty) > coalesce(max(b.qty), 0)
        ORDER BY 1, 2, 3""")).all()
    no_author = c.execute(sa.text(f"""
        SELECT so.tenant_id, so.number FROM sales_orders so WHERE so.status = 'confirmed' AND {AUTHOR} IS NULL
        ORDER BY so.tenant_id, so.id""")).all()
    out = []
    if short:
        out.append("confirmed sales orders need more stock than is on hand: " + "; ".join(
            f"item {i} at warehouse {w} of company {t}: {have} on hand, {need} confirmed ({orders})"
            for t, i, w, have, need, orders in short))
    if no_author:
        out.append("confirmed sales orders with no recorded author: " + ", ".join(
            f"{number} of company {t}" for t, number in no_author))
    return out


def upgrade() -> None:
    c = op.get_bind()
    found = problems(c)
    if found:
        raise RuntimeError("; ".join(found) + ". Nothing was changed: every confirmed order's stock must be on hand at "
                           "its warehouse (receive or make it, or set the order back to draft), and the audit log must "
                           "say who confirmed or created it (docs/roadmap.md, 1.1).")
    op.create_table('stock_reservations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('qty_delta', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('ref_type', sa.String(length=20), nullable=False),
    sa.Column('ref_id', sa.Integer(), nullable=False),
    sa.Column('line_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(kind = 'RESERVE') = (qty_delta > 0)", name='ck_stock_reservations_sign'),
    sa.CheckConstraint("kind IN ('RESERVE', 'RELEASE', 'CONSUME')", name='ck_stock_reservations_kind'),
    sa.CheckConstraint("ref_type IN ('SO')", name='ck_stock_reservations_ref_type'),
    sa.CheckConstraint('qty_delta <> 0', name='ck_stock_reservations_qty'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_stock_reservations_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'user_id'], ['users.tenant_id', 'users.id'], name='fk_stock_reservations_user_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'warehouse_id'], ['warehouses.tenant_id', 'warehouses.id'], name='fk_stock_reservations_warehouse_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_stock_reservations_item', 'stock_reservations', ['tenant_id', 'item_id', 'warehouse_id'], unique=False)
    op.create_index('ix_stock_reservations_ref', 'stock_reservations', ['tenant_id', 'ref_type', 'ref_id', 'line_id'], unique=False)
    op.add_column('stock_balances', sa.Column('reserved', sa.Numeric(precision=18, scale=4), nullable=False,
                                              server_default="0"))   # nothing reserved until the backfill below

    c.execute(sa.text(f"""
        INSERT INTO stock_reservations (tenant_id, item_id, warehouse_id, qty_delta, kind, ref_type, ref_id, line_id,
                                        user_id, created_at)
        SELECT so.tenant_id, l.item_id, so.warehouse_id, l.qty, 'RESERVE', 'SO', so.id, l.id, {AUTHOR}, now()
        {CONFIRMED_LINES} ORDER BY so.id, l.id"""))
    c.execute(sa.text("""
        UPDATE stock_balances b SET reserved = r.held
        FROM (SELECT tenant_id, item_id, warehouse_id, sum(qty_delta) AS held FROM stock_reservations
              GROUP BY tenant_id, item_id, warehouse_id) r
        WHERE b.tenant_id = r.tenant_id AND b.item_id = r.item_id AND b.warehouse_id = r.warehouse_id"""))
    op.create_check_constraint("ck_stock_reserved", "stock_balances", "reserved >= 0 AND reserved <= qty")

    op.execute(NOT_NEGATIVE)
    op.execute("CREATE TRIGGER trg_reservation_not_negative BEFORE INSERT ON stock_reservations "
               "FOR EACH ROW EXECUTE FUNCTION erp_check_reservation_not_negative()")
    op.execute("CREATE TRIGGER trg_append_only_stock_reservations BEFORE UPDATE OR DELETE ON stock_reservations "
               "FOR EACH ROW EXECUTE FUNCTION erp_forbid_change()")
    op.execute("CREATE TRIGGER trg_no_truncate_stock_reservations BEFORE TRUNCATE ON stock_reservations "
               "FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change()")


def downgrade() -> None:
    op.drop_constraint("ck_stock_reserved", "stock_balances", type_="check")
    op.drop_column('stock_balances', 'reserved')
    op.drop_index('ix_stock_reservations_ref', table_name='stock_reservations')
    op.drop_index('ix_stock_reservations_item', table_name='stock_reservations')
    op.drop_table('stock_reservations')      # its triggers go with it
    op.execute("DROP FUNCTION IF EXISTS erp_check_reservation_not_negative()")
