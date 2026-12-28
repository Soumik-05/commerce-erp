"""returns to vendor and debit notes

Roadmap 1.9. Returns to vendor: vendor_returns (numbered RV-26-27-000001 per company and financial year; only its
status changes, posted to reversed, a trigger refuses anything else and refuses reversing one with a debit note) and
vendor_return_lines (append-only; a trigger checks each line against its goods receipt line: of a posted receipt of the
return's PO that is not payable at receipt, its PO line and item, never more than the receipt line less its other posted
returns, and its stock movement a VENDOR_RETURN of the PO out of the return's warehouse of exactly its quantity and
value). Supplier debit notes: supplier_debit_notes (DN-26-27-000001, one per return; append-only except recording the
supplier's credit note number once) and supplier_debit_note_lines (append-only; a trigger checks each line against its
bill line, of a posted bill of the same PO, PO line and item, its return line of the note's return, and that a bill
line's debit notes never come to more than its quantity). Columns po_lines.returned_qty and debited_qty,
supplier_bill_lines.debited_qty, purchase_orders.debited and advanced, with CHECKs (what may be billed is received -
returned - (billed - debited); paid + debited <= billed). Stock movements get the ref type VENDOR_RETURN, journal entries
VENDOR_RETURN and DEBIT_NOTE, every company the account 1500 Supplier Advances (asset).

Existing data: nothing to fill (no returns yet; the new columns are 0). Refused, listed, with nothing changed: a company
with an account 1500 of another type, and any row the new CHECKs would refuse. The downgrade refuses while any return,
debit note or posting of those kinds exists.

Revision ID: 199b0b9eb2a5
Revises: 02098ffe685b
Create Date: 2026-12-28 23:09:01.331082

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '199b0b9eb2a5'
down_revision: Union[str, Sequence[str], None] = '02098ffe685b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


STOCK_REF_TYPES = ("OPENING", "PO_RECEIPT", "MO_CONSUME", "MO_OUTPUT", "SO_SHIP", "SO_RETURN")
JOURNAL_REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT",
                     "RECEIPT", "SO_RETURN", "CREDIT_NOTE", "REFUND")
CHECKS = (("purchase_orders", "ck_purchase_orders_debited",
           "debited >= 0 AND advanced >= 0 AND paid + debited <= billed"),
          ("po_lines", "ck_po_lines_returned", "returned_qty >= 0 AND returned_qty <= received_qty AND debited_qty >= 0 "
                                               "AND debited_qty <= returned_qty AND debited_qty <= billed_qty"),
          ("po_lines", "ck_po_lines_billable", "billed_qty - debited_qty <= received_qty - returned_qty"),
          ("supplier_bill_lines", "ck_supplier_bill_lines_debited", "debited_qty >= 0 AND debited_qty <= qty"))


def _ref_check(types) -> str:
    return "ref_type IN (" + ", ".join(f"'{t}'" for t in types) + ")"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
RETURN_LINE_FN = """CREATE FUNCTION erp_vendor_return_line_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r record; g record; m record; earlier numeric;
BEGIN
    SELECT po_id, warehouse_id, status INTO r FROM vendor_returns WHERE tenant_id = NEW.tenant_id AND id = NEW.return_id;
    SELECT gl.po_line_id, gl.item_id, gl.qty, gr.po_id, gr.status, gr.payable_at_receipt INTO g
      FROM goods_receipt_lines gl JOIN goods_receipts gr ON gr.tenant_id = gl.tenant_id AND gr.id = gl.receipt_id
     WHERE gl.tenant_id = NEW.tenant_id AND gl.id = NEW.receipt_line_id;
    SELECT coalesce(sum(l.qty), 0) INTO earlier FROM vendor_return_lines l
      JOIN vendor_returns x ON x.tenant_id = l.tenant_id AND x.id = l.return_id
     WHERE l.tenant_id = NEW.tenant_id AND l.receipt_line_id = NEW.receipt_line_id AND x.status = 'posted';
    SELECT ref_type, ref_id, item_id, warehouse_id, qty_delta, value_delta, reverses_id INTO m FROM stock_ledger
     WHERE tenant_id = NEW.tenant_id AND id = NEW.ledger_id;
    IF r.status IS DISTINCT FROM 'posted' OR g.po_id IS DISTINCT FROM r.po_id OR g.status <> 'posted'
       OR g.payable_at_receipt OR g.po_line_id IS DISTINCT FROM NEW.po_line_id OR g.item_id IS DISTINCT FROM NEW.item_id
       OR earlier + NEW.qty > g.qty THEN
        RAISE EXCEPTION 'return to vendor line for receipt line % must return from a posted receipt of its own PO, not '
            'payable at receipt, of its PO line and item, no more than it received less its other returns',
            NEW.receipt_line_id USING ERRCODE = 'check_violation';
    END IF;
    IF m.ref_type IS DISTINCT FROM 'VENDOR_RETURN' OR m.ref_id IS DISTINCT FROM r.po_id OR m.item_id <> NEW.item_id
       OR m.warehouse_id <> r.warehouse_id OR m.qty_delta <> -NEW.qty OR m.value_delta <> -NEW.value
       OR m.reverses_id IS NOT NULL THEN
        RAISE EXCEPTION 'return to vendor line % must point at its own stock movement: VENDOR_RETURN of its PO, out of '
            'its warehouse, its quantity and value', NEW.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
RETURN_CHANGE_FN = """CREATE FUNCTION erp_vendor_return_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'return to vendor %: never deleted', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.tenant_id, NEW.number, NEW.po_id, NEW.vendor_id, NEW.warehouse_id, NEW.entry_date, NEW.value, NEW.grni_value,
        NEW.entry_id, NEW.reason, NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.po_id,
        OLD.vendor_id, OLD.warehouse_id, OLD.entry_date, OLD.value, OLD.grni_value, OLD.entry_id, OLD.reason,
        OLD.created_by, OLD.created_at)
       OR NOT (OLD.status = 'posted' AND NEW.status IN ('posted', 'reversed')) THEN
        RAISE EXCEPTION 'return to vendor %: only its status changes, posted to reversed', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'reversed' AND EXISTS (SELECT 1 FROM supplier_debit_notes n WHERE n.tenant_id = OLD.tenant_id
                                           AND n.return_id = OLD.id) THEN
        RAISE EXCEPTION 'return to vendor % has a debit note: it stands', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
NOTE_CHANGE_FN = """CREATE FUNCTION erp_debit_note_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'UPDATE' OR OLD.supplier_credit_ref IS NOT NULL OR NEW.supplier_credit_ref IS NULL
       OR (NEW.tenant_id, NEW.number, NEW.po_id, NEW.vendor_id, NEW.return_id, NEW.note_date, NEW.net_total,
           NEW.cgst_total, NEW.sgst_total, NEW.igst_total, NEW.tax_total, NEW.total, NEW.cost, NEW.variance, NEW.ap_amount,
           NEW.advance_amount, NEW.entry_id, NEW.created_by, NEW.created_at)
          IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.po_id, OLD.vendor_id, OLD.return_id, OLD.note_date,
           OLD.net_total, OLD.cgst_total, OLD.sgst_total, OLD.igst_total, OLD.tax_total, OLD.total, OLD.cost, OLD.variance,
           OLD.ap_amount, OLD.advance_amount, OLD.entry_id, OLD.created_by, OLD.created_at) THEN
        RAISE EXCEPTION 'debit note %: append-only; only the supplier''s credit note number is recorded, once', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
NOTE_LINE_FN = """CREATE FUNCTION erp_debit_note_line_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n record; b record; rl record; earlier numeric;
BEGIN
    SELECT po_id, return_id INTO n FROM supplier_debit_notes WHERE tenant_id = NEW.tenant_id AND id = NEW.note_id;
    SELECT bl.bill_id, bl.po_line_id, bl.item_id, bl.qty, sb.po_id, sb.status INTO b
      FROM supplier_bill_lines bl JOIN supplier_bills sb ON sb.tenant_id = bl.tenant_id AND sb.id = bl.bill_id
     WHERE bl.tenant_id = NEW.tenant_id AND bl.id = NEW.bill_line_id;
    SELECT return_id, po_line_id INTO rl FROM vendor_return_lines WHERE tenant_id = NEW.tenant_id AND id = NEW.return_line_id;
    SELECT coalesce(sum(qty), 0) INTO earlier FROM supplier_debit_note_lines
     WHERE tenant_id = NEW.tenant_id AND bill_line_id = NEW.bill_line_id;
    IF b.bill_id IS DISTINCT FROM NEW.bill_id OR b.po_id IS DISTINCT FROM n.po_id OR b.status <> 'posted'
       OR b.po_line_id IS DISTINCT FROM NEW.po_line_id OR b.item_id IS DISTINCT FROM NEW.item_id
       OR rl.return_id IS DISTINCT FROM n.return_id OR rl.po_line_id IS DISTINCT FROM NEW.po_line_id
       OR earlier + NEW.qty > b.qty THEN
        RAISE EXCEPTION 'debit note line for bill line % must be of a posted bill of its own PO, its PO line and item, '
            'for a line of its note''s return, no more than the bill line less its other debit notes', NEW.bill_line_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def upgrade() -> None:
    c = op.get_bind()
    problems = [f"company {t} has an account 1500 of type {typ}" for t, typ in c.execute(sa.text(
        "SELECT tenant_id, type FROM accounts WHERE code = '1500' AND type <> 'asset' ORDER BY tenant_id")).all()]
    zero = {"returned_qty": "0", "debited_qty": "0", "debited": "0", "advanced": "0"}   # longer names first
    for table, name, check in CHECKS:
        expr = check
        for column, value in zero.items():
            expr = expr.replace(column, value)
        problems += [f"{table} row {i} would break {name}" for (i,) in c.execute(sa.text(
            f"SELECT id FROM {table} WHERE NOT ({expr}) ORDER BY id")).all()]
    if problems:
        raise RuntimeError("rows that returns to vendor cannot accept: " + "; ".join(problems) + ". Nothing was changed.")
    c.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) SELECT t.id, '1500', 'Supplier Advances', "
                      "'asset' FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.tenant_id = t.id "
                      "AND a.code = '1500')"))
    op.drop_constraint("ck_stock_ledger_ref_type", "stock_ledger", type_="check")
    op.create_check_constraint("ck_stock_ledger_ref_type", "stock_ledger",
                               _ref_check(STOCK_REF_TYPES + ("VENDOR_RETURN",)))
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries",
                               _ref_check(JOURNAL_REF_TYPES + ("VENDOR_RETURN", "DEBIT_NOTE")))
    for t in ("goods_receipt_lines", "supplier_bill_lines"):     # composite keys the new lines point at
        op.create_unique_constraint(f"uq_{t}_tenant_id", t, ["tenant_id", "id"])
    op.create_table('vendor_returns',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('po_id', sa.Integer(), nullable=False),
    sa.Column('vendor_id', sa.Integer(), nullable=False),
    sa.Column('warehouse_id', sa.Integer(), nullable=False),
    sa.Column('entry_date', sa.Date(), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('grni_value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('reason', sa.String(length=200), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_vendor_returns_status'),
    sa.CheckConstraint('value >= 0 AND grni_value >= 0', name='ck_vendor_returns_value'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_vendor_returns_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_vendor_returns_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.id'], name='fk_vendor_returns_po_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['partners.tenant_id', 'partners.id'], name='fk_vendor_returns_vendor_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'warehouse_id'], ['warehouses.tenant_id', 'warehouses.id'], name='fk_vendor_returns_warehouse_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_vendor_returns_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_vendor_returns_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_vendor_returns_date', 'vendor_returns', ['tenant_id', 'entry_date'], unique=False)
    op.create_index('ix_vendor_returns_po', 'vendor_returns', ['tenant_id', 'po_id'], unique=False)
    op.create_table('supplier_debit_notes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('po_id', sa.Integer(), nullable=False),
    sa.Column('vendor_id', sa.Integer(), nullable=False),
    sa.Column('return_id', sa.Integer(), nullable=False),
    sa.Column('note_date', sa.Date(), nullable=False),
    sa.Column('net_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('sgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('igst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('tax_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cost', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('variance', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('ap_amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('advance_amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('supplier_credit_ref', sa.String(length=50), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('total = net_total + tax_total AND tax_total = cgst_total + sgst_total + igst_total AND cgst_total = sgst_total AND total = ap_amount + advance_amount AND net_total >= 0 AND cgst_total >= 0 AND igst_total >= 0 AND ap_amount >= 0 AND advance_amount >= 0 AND cost >= 0 AND variance = cost - net_total', name='ck_supplier_debit_notes_amounts'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_supplier_debit_notes_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_supplier_debit_notes_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.id'], name='fk_supplier_debit_notes_po_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_id'], ['vendor_returns.tenant_id', 'vendor_returns.id'], name='fk_supplier_debit_notes_return_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['partners.tenant_id', 'partners.id'], name='fk_supplier_debit_notes_vendor_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_supplier_debit_notes_entry_id'),
    sa.UniqueConstraint('return_id', name='uq_supplier_debit_notes_return_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_supplier_debit_notes_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_supplier_debit_notes_date', 'supplier_debit_notes', ['tenant_id', 'note_date'], unique=False)
    op.create_index('ix_supplier_debit_notes_po', 'supplier_debit_notes', ['tenant_id', 'po_id'], unique=False)
    op.create_table('vendor_return_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('return_id', sa.Integer(), nullable=False),
    sa.Column('receipt_line_id', sa.Integer(), nullable=False),
    sa.Column('po_line_id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('unbilled_qty', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('unbilled_value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('grni_value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('ledger_id', sa.Integer(), nullable=False),
    sa.CheckConstraint('qty > 0 AND value >= 0', name='ck_vendor_return_lines_qty'),
    sa.CheckConstraint('unbilled_qty >= 0 AND unbilled_qty <= qty AND unbilled_value >= 0 AND unbilled_value <= value AND grni_value >= 0', name='ck_vendor_return_lines_unbilled'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_vendor_return_lines_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'ledger_id'], ['stock_ledger.tenant_id', 'stock_ledger.id'], name='fk_vendor_return_lines_ledger_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'po_line_id'], ['po_lines.tenant_id', 'po_lines.id'], name='fk_vendor_return_lines_po_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'receipt_line_id'], ['goods_receipt_lines.tenant_id', 'goods_receipt_lines.id'], name='fk_vendor_return_lines_receipt_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_id'], ['vendor_returns.tenant_id', 'vendor_returns.id'], name='fk_vendor_return_lines_return_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ledger_id', name='uq_vendor_return_lines_ledger_id'),
    sa.UniqueConstraint('return_id', 'receipt_line_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_vendor_return_lines_tenant_id')
    )
    op.create_index('ix_vendor_return_lines_receipt_line', 'vendor_return_lines', ['tenant_id', 'receipt_line_id'], unique=False)
    op.create_table('supplier_debit_note_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('note_id', sa.Integer(), nullable=False),
    sa.Column('return_line_id', sa.Integer(), nullable=False),
    sa.Column('bill_id', sa.Integer(), nullable=False),
    sa.Column('bill_line_id', sa.Integer(), nullable=False),
    sa.Column('po_line_id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('unit_price', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cost', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('gst_rate', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('supply', sa.String(length=5), nullable=True),
    sa.Column('cgst', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('sgst', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('igst', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('gst_reversed', sa.Boolean(), nullable=False),
    sa.CheckConstraint("supply IN ('intra', 'inter')", name='ck_supplier_debit_note_lines_supply'),
    sa.CheckConstraint('cgst = sgst AND cgst >= 0 AND igst >= 0 AND (cgst = 0 OR igst = 0) AND (gst_reversed OR (cgst = 0 AND igst = 0))', name='ck_supplier_debit_note_lines_gst'),
    sa.CheckConstraint('qty > 0 AND value >= 0 AND cost >= 0', name='ck_supplier_debit_note_lines_qty'),
    sa.ForeignKeyConstraint(['tenant_id', 'bill_id'], ['supplier_bills.tenant_id', 'supplier_bills.id'], name='fk_supplier_debit_note_lines_bill_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'bill_line_id'], ['supplier_bill_lines.tenant_id', 'supplier_bill_lines.id'], name='fk_supplier_debit_note_lines_bill_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_supplier_debit_note_lines_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'note_id'], ['supplier_debit_notes.tenant_id', 'supplier_debit_notes.id'], name='fk_supplier_debit_note_lines_note_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'po_line_id'], ['po_lines.tenant_id', 'po_lines.id'], name='fk_supplier_debit_note_lines_po_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_line_id'], ['vendor_return_lines.tenant_id', 'vendor_return_lines.id'], name='fk_supplier_debit_note_lines_return_line_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('return_line_id', 'bill_line_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_supplier_debit_note_lines_tenant_id')
    )
    op.create_index('ix_supplier_debit_note_lines_bill_line', 'supplier_debit_note_lines', ['tenant_id', 'bill_line_id'], unique=False)
    op.create_index('ix_supplier_debit_note_lines_note', 'supplier_debit_note_lines', ['tenant_id', 'note_id'], unique=False)
    op.add_column('po_lines', sa.Column('returned_qty', sa.Numeric(precision=18, scale=4), server_default='0', nullable=False))
    op.add_column('po_lines', sa.Column('debited_qty', sa.Numeric(precision=18, scale=4), server_default='0', nullable=False))
    op.add_column('purchase_orders', sa.Column('debited', sa.Numeric(precision=18, scale=2), server_default='0', nullable=False))
    op.add_column('purchase_orders', sa.Column('advanced', sa.Numeric(precision=18, scale=2), server_default='0', nullable=False))
    op.add_column('supplier_bill_lines', sa.Column('debited_qty', sa.Numeric(precision=18, scale=4), server_default='0', nullable=False))
    for table, name, check in CHECKS:
        op.create_check_constraint(name, table, check)
    for t in ("vendor_return_lines", "supplier_debit_note_lines"):
        for statement in FORBID.format(t=t).split("\n"):
            op.execute(statement)
    op.execute(RETURN_LINE_FN)
    op.execute("CREATE TRIGGER trg_vendor_return_lines_check BEFORE INSERT ON vendor_return_lines FOR EACH ROW "
               "EXECUTE FUNCTION erp_vendor_return_line_check()")
    op.execute(RETURN_CHANGE_FN)
    op.execute("CREATE TRIGGER trg_vendor_returns_change BEFORE UPDATE OR DELETE ON vendor_returns FOR EACH ROW "
               "EXECUTE FUNCTION erp_vendor_return_change()")
    op.execute("CREATE TRIGGER trg_no_truncate_vendor_returns BEFORE TRUNCATE ON vendor_returns FOR EACH STATEMENT "
               "EXECUTE FUNCTION erp_forbid_change()")
    op.execute(NOTE_CHANGE_FN)
    op.execute("CREATE TRIGGER trg_debit_notes_change BEFORE UPDATE OR DELETE ON supplier_debit_notes FOR EACH ROW "
               "EXECUTE FUNCTION erp_debit_note_change()")
    op.execute("CREATE TRIGGER trg_no_truncate_supplier_debit_notes BEFORE TRUNCATE ON supplier_debit_notes "
               "FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change()")
    op.execute(NOTE_LINE_FN)
    op.execute("CREATE TRIGGER trg_debit_note_lines_check BEFORE INSERT ON supplier_debit_note_lines FOR EACH ROW "
               "EXECUTE FUNCTION erp_debit_note_line_check()")


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text(
        "SELECT tenant_id, sum(n) FROM (SELECT tenant_id, count(*) AS n FROM journal_entries WHERE ref_type IN "
        "('VENDOR_RETURN', 'DEBIT_NOTE') GROUP BY tenant_id UNION ALL SELECT tenant_id, count(*) FROM stock_ledger "
        "WHERE ref_type = 'VENDOR_RETURN' GROUP BY tenant_id UNION ALL SELECT tenant_id, count(*) FROM vendor_returns "
        "GROUP BY tenant_id) x GROUP BY tenant_id ORDER BY tenant_id")).all()
    if found:
        raise RuntimeError("returns to vendor posted since 1.9, which the earlier schema cannot read: " +
                           ", ".join(f"{n} rows of company {t}" for t, n in found) + ". Nothing was changed.")
    for table, name, _ in CHECKS:
        op.drop_constraint(name, table, type_="check")
    op.drop_column('supplier_bill_lines', 'debited_qty')
    op.drop_column('purchase_orders', 'advanced')
    op.drop_column('purchase_orders', 'debited')
    op.drop_column('po_lines', 'debited_qty')
    op.drop_column('po_lines', 'returned_qty')
    op.drop_index('ix_supplier_debit_note_lines_note', table_name='supplier_debit_note_lines')
    op.drop_index('ix_supplier_debit_note_lines_bill_line', table_name='supplier_debit_note_lines')
    op.drop_table('supplier_debit_note_lines')
    op.drop_index('ix_vendor_return_lines_receipt_line', table_name='vendor_return_lines')
    op.drop_table('vendor_return_lines')
    op.drop_index('ix_supplier_debit_notes_po', table_name='supplier_debit_notes')
    op.drop_index('ix_supplier_debit_notes_date', table_name='supplier_debit_notes')
    op.drop_table('supplier_debit_notes')
    op.drop_index('ix_vendor_returns_po', table_name='vendor_returns')
    op.drop_index('ix_vendor_returns_date', table_name='vendor_returns')
    op.drop_table('vendor_returns')                # their triggers go with them
    for t in ("goods_receipt_lines", "supplier_bill_lines"):
        op.drop_constraint(f"uq_{t}_tenant_id", t, type_="unique")
    for fn in ("erp_vendor_return_line_check", "erp_vendor_return_change", "erp_debit_note_change",
               "erp_debit_note_line_check"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _ref_check(JOURNAL_REF_TYPES))
    op.drop_constraint("ck_stock_ledger_ref_type", "stock_ledger", type_="check")
    op.create_check_constraint("ck_stock_ledger_ref_type", "stock_ledger", _ref_check(STOCK_REF_TYPES))
    c.execute(sa.text("DELETE FROM accounts a WHERE a.code = '1500' AND a.name = 'Supplier Advances' AND NOT EXISTS (SELECT 1 FROM journal_lines l "
                      "WHERE l.account_id = a.id)"))
