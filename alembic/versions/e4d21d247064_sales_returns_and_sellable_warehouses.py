"""sales returns and sellable warehouses

Roadmap 1.7, part 1. warehouses.sellable (true for every existing warehouse): stock in a warehouse that is not is
never ordered, reserved or shipped (a returns quarantine). Sales returns: sales_returns (numbered SR-26-27-000001 per
company and financial year; its shipment of its own order, by a composite key on shipments (tenant_id, so_id, id);
only its status changes, posted to reversed, a trigger refuses anything else) and sales_return_lines (append-only;
a trigger checks each line against its shipment line: of the return's invoiced shipment, its order line and item,
never more than the shipment line less its other posted returns, and its stock movement an SO_RETURN of the order
into the return's warehouse of exactly its quantity and value). so_lines.returned_qty (CHECK 0 <= returned <=
invoiced). Stock movements and journal entries get the ref type SO_RETURN.

Existing data: nothing to fill (no returns yet; returned_qty 0). The downgrade refuses while any SO_RETURN posting or
return exists.

Revision ID: e4d21d247064
Revises: b31bc2f075ef
Create Date: 2026-12-28 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e4d21d247064'
down_revision: Union[str, Sequence[str], None] = 'b31bc2f075ef'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STOCK_REF_TYPES = ("OPENING", "PO_RECEIPT", "MO_CONSUME", "MO_OUTPUT", "SO_SHIP")
JOURNAL_REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT",
                     "RECEIPT")


def _ref_check(types) -> str:
    return "ref_type IN (" + ", ".join(f"'{t}'" for t in types) + ")"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
LINE_FN = """CREATE FUNCTION erp_sales_return_line_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r record; s record; m record; earlier numeric;
BEGIN
    SELECT so_id, shipment_id, warehouse_id, status INTO r FROM sales_returns
     WHERE tenant_id = NEW.tenant_id AND id = NEW.return_id;
    SELECT sl.shipment_id, sl.so_line_id, sl.item_id, sl.qty, sh.status,
           EXISTS (SELECT 1 FROM invoice_lines il WHERE il.tenant_id = sl.tenant_id AND il.shipment_line_id = sl.id) AS invoiced
      INTO s FROM shipment_lines sl JOIN shipments sh ON sh.tenant_id = sl.tenant_id AND sh.id = sl.shipment_id
     WHERE sl.tenant_id = NEW.tenant_id AND sl.id = NEW.shipment_line_id;
    SELECT coalesce(sum(l.qty), 0) INTO earlier FROM sales_return_lines l
      JOIN sales_returns x ON x.tenant_id = l.tenant_id AND x.id = l.return_id
     WHERE l.tenant_id = NEW.tenant_id AND l.shipment_line_id = NEW.shipment_line_id AND x.status = 'posted';
    SELECT ref_type, ref_id, item_id, warehouse_id, qty_delta, value_delta, reverses_id INTO m FROM stock_ledger
     WHERE tenant_id = NEW.tenant_id AND id = NEW.ledger_id;
    IF r.status IS DISTINCT FROM 'posted' OR s.shipment_id IS DISTINCT FROM r.shipment_id OR s.status <> 'posted'
       OR NOT s.invoiced OR s.so_line_id IS DISTINCT FROM NEW.so_line_id OR s.item_id IS DISTINCT FROM NEW.item_id
       OR earlier + NEW.qty > s.qty THEN
        RAISE EXCEPTION 'return line for shipment line % must return from its own invoiced, posted shipment, of its order line '
            'and item, no more than it shipped less its other returns', NEW.shipment_line_id USING ERRCODE = 'check_violation';
    END IF;
    IF m.ref_type IS DISTINCT FROM 'SO_RETURN' OR m.ref_id IS DISTINCT FROM r.so_id OR m.item_id <> NEW.item_id
       OR m.warehouse_id <> r.warehouse_id OR m.qty_delta <> NEW.qty OR m.value_delta <> NEW.value
       OR m.reverses_id IS NOT NULL THEN
        RAISE EXCEPTION 'return line % must point at its own stock movement: SO_RETURN of its order, into its warehouse, '
            'its quantity and value', NEW.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
CHANGE_FN = """CREATE FUNCTION erp_sales_return_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.tenant_id, NEW.number, NEW.so_id, NEW.shipment_id, NEW.warehouse_id, NEW.entry_date, NEW.value, NEW.entry_id,
        NEW.reason, NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.so_id, OLD.shipment_id,
        OLD.warehouse_id, OLD.entry_date, OLD.value, OLD.entry_id, OLD.reason, OLD.created_by, OLD.created_at)
       OR NOT (OLD.status = 'posted' AND NEW.status IN ('posted', 'reversed')) THEN
        RAISE EXCEPTION 'sales return %: only its status changes, posted to reversed', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def upgrade() -> None:
    op.add_column('warehouses', sa.Column('sellable', sa.Boolean(), server_default=sa.true(), nullable=False))
    op.drop_constraint("ck_stock_ledger_ref_type", "stock_ledger", type_="check")
    op.create_check_constraint("ck_stock_ledger_ref_type", "stock_ledger", _ref_check(STOCK_REF_TYPES + ("SO_RETURN",)))
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries",
                               _ref_check(JOURNAL_REF_TYPES + ("SO_RETURN",)))
    op.add_column('so_lines', sa.Column('returned_qty', sa.Numeric(precision=18, scale=4), server_default='0',
                                        nullable=False))
    op.create_check_constraint("ck_so_lines_returned", "so_lines", "returned_qty >= 0 AND returned_qty <= invoiced_qty")
    op.create_unique_constraint("uq_shipments_so_id", "shipments", ["tenant_id", "so_id", "id"])
    op.create_table('sales_returns',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('so_id', sa.Integer(), nullable=False),
    sa.Column('shipment_id', sa.Integer(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('entry_date', sa.Date(), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('reason', sa.String(length=200), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_sales_returns_status'),
    sa.CheckConstraint('value >= 0', name='ck_sales_returns_value'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_sales_returns_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_sales_returns_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_id', 'shipment_id'], ['shipments.tenant_id', 'shipments.so_id', 'shipments.id'], name='fk_sales_returns_shipment_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_id'], ['sales_orders.tenant_id', 'sales_orders.id'], name='fk_sales_returns_so_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'warehouse_id'], ['warehouses.tenant_id', 'warehouses.id'], name='fk_sales_returns_warehouse_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_sales_returns_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_sales_returns_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_sales_returns_date', 'sales_returns', ['tenant_id', 'entry_date'], unique=False)
    op.create_index('ix_sales_returns_so', 'sales_returns', ['tenant_id', 'so_id'], unique=False)
    op.create_table('sales_return_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('return_id', sa.Integer(), nullable=False),
    sa.Column('shipment_line_id', sa.Integer(), nullable=False),
    sa.Column('so_line_id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('ledger_id', sa.Integer(), nullable=False),
    sa.CheckConstraint('qty > 0', name='ck_sales_return_lines_qty'),
    sa.CheckConstraint('value >= 0', name='ck_sales_return_lines_value'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_sales_return_lines_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'ledger_id'], ['stock_ledger.tenant_id', 'stock_ledger.id'], name='fk_sales_return_lines_ledger_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_id'], ['sales_returns.tenant_id', 'sales_returns.id'], name='fk_sales_return_lines_return_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'shipment_line_id'], ['shipment_lines.tenant_id', 'shipment_lines.id'], name='fk_sales_return_lines_shipment_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_line_id'], ['so_lines.tenant_id', 'so_lines.id'], name='fk_sales_return_lines_so_line_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ledger_id', name='uq_sales_return_lines_ledger_id'),
    sa.UniqueConstraint('return_id', 'shipment_line_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_sales_return_lines_tenant_id')
    )
    op.create_index('ix_sales_return_lines_shipment_line', 'sales_return_lines', ['tenant_id', 'shipment_line_id'],
                    unique=False)
    for statement in FORBID.format(t="sales_return_lines").split("\n"):
        op.execute(statement)
    op.execute(LINE_FN)
    op.execute("CREATE TRIGGER trg_sales_return_lines_check BEFORE INSERT ON sales_return_lines FOR EACH ROW "
               "EXECUTE FUNCTION erp_sales_return_line_check()")
    op.execute(CHANGE_FN)
    op.execute("CREATE TRIGGER trg_sales_returns_change BEFORE UPDATE ON sales_returns FOR EACH ROW "
               "EXECUTE FUNCTION erp_sales_return_change()")
    op.execute("CREATE TRIGGER trg_no_truncate_sales_returns BEFORE TRUNCATE ON sales_returns FOR EACH STATEMENT "
               "EXECUTE FUNCTION erp_forbid_change()")


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text(
        "SELECT tenant_id, sum(n) FROM (SELECT tenant_id, count(*) AS n FROM journal_entries WHERE ref_type = 'SO_RETURN' "
        "GROUP BY tenant_id UNION ALL SELECT tenant_id, count(*) FROM stock_ledger WHERE ref_type = 'SO_RETURN' "
        "GROUP BY tenant_id UNION ALL SELECT tenant_id, count(*) FROM sales_returns GROUP BY tenant_id) x "
        "GROUP BY tenant_id ORDER BY tenant_id")).all()
    if found:
        raise RuntimeError("sales returns posted since 1.7, which the earlier schema cannot read: " +
                           ", ".join(f"{n} rows of company {t}" for t, n in found) + ". Nothing was changed.")
    op.drop_index('ix_sales_return_lines_shipment_line', table_name='sales_return_lines')
    op.drop_table('sales_return_lines')            # their triggers go with them
    op.drop_index('ix_sales_returns_so', table_name='sales_returns')
    op.drop_index('ix_sales_returns_date', table_name='sales_returns')
    op.drop_table('sales_returns')
    for fn in ("erp_sales_return_change", "erp_sales_return_line_check"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_constraint("uq_shipments_so_id", "shipments", type_="unique")
    op.drop_constraint("ck_so_lines_returned", "so_lines", type_="check")
    op.drop_column('so_lines', 'returned_qty')
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _ref_check(JOURNAL_REF_TYPES))
    op.drop_constraint("ck_stock_ledger_ref_type", "stock_ledger", type_="check")
    op.create_check_constraint("ck_stock_ledger_ref_type", "stock_ledger", _ref_check(STOCK_REF_TYPES))
    op.drop_column('warehouses', 'sellable')
