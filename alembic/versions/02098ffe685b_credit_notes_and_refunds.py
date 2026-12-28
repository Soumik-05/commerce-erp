"""credit notes and refunds

Roadmap 1.7, part 2. credit_notes and credit_note_lines (append-only; numbered CN-26-27-000001; one per return; a
trigger checks a note against its order, invoice, customer and posted return, and each line against its invoice line
and return line, an invoice line's credit notes never coming to more than it), customer_refunds (append-only;
RF-26-27-000001; of a posted receipt of the same customer). invoice_balances.credited and sales_orders.credited (what
credit notes gave back: CHECKs allocated + credited <= total and paid + credited <= invoiced), customer_receipts.refunded
(CHECK unallocated + refunded <= amount; the receipt change trigger lets it grow only while posted). Allocations get
the kind credit_note (taken off by a credit note), journal entries the ref types CREDIT_NOTE and REFUND, every company
the account 4100 Sales Returns (income). A return with a credit note is never reversed (its change trigger).

Existing data: nothing to fill (no credit notes or refunds yet). Refused, listed, with nothing changed: a company with
an account 4100 of another type. The downgrade refuses while any credit note or refund exists.

Revision ID: 02098ffe685b
Revises: e4d21d247064
Create Date: 2026-12-28 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '02098ffe685b'
down_revision: Union[str, Sequence[str], None] = 'e4d21d247064'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JOURNAL_REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT",
                     "RECEIPT", "SO_RETURN")
KINDS = ("allocation", "unallocation", "receipt_reversal")
RECEIPTS_CHECK = "amount > 0 AND unallocated >= 0 AND unallocated <= amount AND (status = 'posted' OR unallocated = 0)"
BALANCES_CHECK = "allocated >= 0 AND allocated <= total"
ORDERS_CHECK = "paid >= 0 AND paid <= invoiced"


def _in(column, values) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
NOTE_FN = """CREATE FUNCTION erp_credit_note_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE i record; r record;
BEGIN
    SELECT so_id, customer_id INTO i FROM invoices WHERE tenant_id = NEW.tenant_id AND id = NEW.invoice_id;
    SELECT so_id, shipment_id, status INTO r FROM sales_returns WHERE tenant_id = NEW.tenant_id AND id = NEW.return_id;
    IF i.so_id IS DISTINCT FROM NEW.so_id OR i.customer_id IS DISTINCT FROM NEW.customer_id
       OR r.so_id IS DISTINCT FROM NEW.so_id OR r.status IS DISTINCT FROM 'posted'
       OR NOT EXISTS (SELECT 1 FROM invoice_lines il JOIN shipment_lines sl ON sl.tenant_id = il.tenant_id
                         AND sl.id = il.shipment_line_id
                      WHERE il.tenant_id = NEW.tenant_id AND il.invoice_id = NEW.invoice_id AND sl.shipment_id = r.shipment_id) THEN
        RAISE EXCEPTION 'credit note % must credit its own order''s invoice of its customer, for a posted return of a shipment '
            'that invoice bills', NEW.number USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
NOTE_LINE_FN = """CREATE FUNCTION erp_credit_note_line_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n record; il record; rl record; so_far record;
BEGIN
    SELECT invoice_id, return_id INTO n FROM credit_notes WHERE tenant_id = NEW.tenant_id AND id = NEW.credit_note_id;
    SELECT invoice_id, shipment_line_id, qty, taxable_value, coalesce(cgst, 0) AS cgst, coalesce(sgst, 0) AS sgst,
           coalesce(igst, 0) AS igst, tax INTO il FROM invoice_lines WHERE tenant_id = NEW.tenant_id AND id = NEW.invoice_line_id;
    SELECT return_id, shipment_line_id, qty INTO rl FROM sales_return_lines
     WHERE tenant_id = NEW.tenant_id AND id = NEW.return_line_id;
    SELECT coalesce(sum(qty), 0) AS qty, coalesce(sum(taxable_value), 0) AS taxable, coalesce(sum(cgst), 0) AS cgst,
           coalesce(sum(sgst), 0) AS sgst, coalesce(sum(igst), 0) AS igst, coalesce(sum(tax), 0) AS tax
      INTO so_far FROM credit_note_lines WHERE tenant_id = NEW.tenant_id AND invoice_line_id = NEW.invoice_line_id;
    IF il.invoice_id IS DISTINCT FROM n.invoice_id OR rl.return_id IS DISTINCT FROM n.return_id
       OR rl.shipment_line_id IS DISTINCT FROM il.shipment_line_id OR rl.qty IS DISTINCT FROM NEW.qty
       OR so_far.qty + NEW.qty > il.qty OR so_far.taxable + NEW.taxable_value > il.taxable_value
       OR so_far.cgst + coalesce(NEW.cgst, 0) > il.cgst OR so_far.sgst + coalesce(NEW.sgst, 0) > il.sgst
       OR so_far.igst + coalesce(NEW.igst, 0) > il.igst OR so_far.tax + NEW.tax > il.tax THEN
        RAISE EXCEPTION 'credit note line for invoice line % must credit its own return line of that invoice line, no more '
            'than the invoice line has left', NEW.invoice_line_id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
REFUND_FN = """CREATE FUNCTION erp_customer_refund_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r record;
BEGIN
    SELECT customer_id, status, receipt_date INTO r FROM customer_receipts WHERE tenant_id = NEW.tenant_id AND id = NEW.receipt_id;
    IF r.customer_id IS DISTINCT FROM NEW.customer_id OR r.status IS DISTINCT FROM 'posted' OR NEW.refund_date < r.receipt_date THEN
        RAISE EXCEPTION 'refund % must give back a posted receipt of its own customer, dated on or after it', NEW.number
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
RECEIPT_CHANGE_FN = """CREATE OR REPLACE FUNCTION erp_receipt_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD.entry_id IS NOT NULL AND NEW.entry_id IS DISTINCT FROM OLD.entry_id)
       OR (NEW.tenant_id, NEW.number, NEW.customer_id, NEW.receipt_date, NEW.amount, NEW.method, NEW.reference,
           NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.customer_id, OLD.receipt_date,
           OLD.amount, OLD.method, OLD.reference, OLD.created_by, OLD.created_at)
       OR NEW.refunded < OLD.refunded
       OR (OLD.status = 'reversed' AND (NEW.status, NEW.unallocated, NEW.refunded)
           IS DISTINCT FROM (OLD.status, OLD.unallocated, OLD.refunded)) THEN
        RAISE EXCEPTION 'customer receipt %: only its status (posted to reversed), unallocated amount and refunds (growing) '
            'change', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
RECEIPT_CHANGE_FN_BEFORE = """CREATE OR REPLACE FUNCTION erp_receipt_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD.entry_id IS NOT NULL AND NEW.entry_id IS DISTINCT FROM OLD.entry_id)
       OR (NEW.tenant_id, NEW.number, NEW.customer_id, NEW.receipt_date, NEW.amount, NEW.method, NEW.reference,
           NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.customer_id, OLD.receipt_date,
           OLD.amount, OLD.method, OLD.reference, OLD.created_by, OLD.created_at)
       OR (OLD.status = 'reversed' AND (NEW.status, NEW.unallocated) IS DISTINCT FROM (OLD.status, OLD.unallocated)) THEN
        RAISE EXCEPTION 'customer receipt %: only its status (posted to reversed) and unallocated amount change', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
RETURN_CHANGE_FN = """CREATE OR REPLACE FUNCTION erp_sales_return_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.tenant_id, NEW.number, NEW.so_id, NEW.shipment_id, NEW.warehouse_id, NEW.entry_date, NEW.value, NEW.entry_id,
        NEW.reason, NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.so_id, OLD.shipment_id,
        OLD.warehouse_id, OLD.entry_date, OLD.value, OLD.entry_id, OLD.reason, OLD.created_by, OLD.created_at)
       OR NOT (OLD.status = 'posted' AND NEW.status IN ('posted', 'reversed')) THEN
        RAISE EXCEPTION 'sales return %: only its status changes, posted to reversed', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'reversed' AND EXISTS (SELECT 1 FROM credit_notes c WHERE c.tenant_id = NEW.tenant_id
                                           AND c.return_id = NEW.id) THEN
        RAISE EXCEPTION 'sales return % has a credit note: it is not reversed', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
RETURN_CHANGE_FN_BEFORE = """CREATE OR REPLACE FUNCTION erp_sales_return_change() RETURNS trigger LANGUAGE plpgsql AS $$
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
    c = op.get_bind()
    # A run from before 1.6 in one transaction leaves the receipts migration's deferred checks pending, and PostgreSQL
    # refuses to ALTER a table with pending trigger events: run those checks now.
    c.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    clash = c.execute(sa.text("SELECT tenant_id, type FROM accounts WHERE code = '4100' AND type <> 'income' "
                              "ORDER BY tenant_id")).all()
    if clash:
        raise RuntimeError("accounts that block 4100 Sales Returns: " +
                           "; ".join(f"company {t} has an account 4100 of type {typ}" for t, typ in clash) +
                           ". Nothing was changed.")
    c.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) SELECT t.id, '4100', 'Sales Returns', 'income' "
                      "FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.tenant_id = t.id AND a.code = '4100')"))
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries",
                               _in("ref_type", JOURNAL_REF_TYPES + ("CREDIT_NOTE", "REFUND")))
    op.drop_constraint("ck_receipt_allocations_kind", "receipt_allocations", type_="check")
    op.create_check_constraint("ck_receipt_allocations_kind", "receipt_allocations", _in("kind", KINDS + ("credit_note",)))
    op.add_column('invoice_balances', sa.Column('credited', sa.Numeric(precision=18, scale=2), server_default='0',
                                                nullable=False))
    op.drop_constraint("ck_invoice_balances_allocated", "invoice_balances", type_="check")
    op.create_check_constraint("ck_invoice_balances_allocated", "invoice_balances",
                               "allocated >= 0 AND credited >= 0 AND allocated + credited <= total")
    op.add_column('sales_orders', sa.Column('credited', sa.Numeric(precision=18, scale=2), server_default='0',
                                            nullable=False))
    op.drop_constraint("ck_sales_orders_paid", "sales_orders", type_="check")
    op.create_check_constraint("ck_sales_orders_paid", "sales_orders",
                               "paid >= 0 AND credited >= 0 AND paid + credited <= invoiced")
    op.add_column('customer_receipts', sa.Column('refunded', sa.Numeric(precision=18, scale=2), server_default='0',
                                                 nullable=False))
    op.drop_constraint("ck_customer_receipts_amounts", "customer_receipts", type_="check")
    op.create_check_constraint("ck_customer_receipts_amounts", "customer_receipts",
                               "amount > 0 AND unallocated >= 0 AND refunded >= 0 AND unallocated + refunded <= amount "
                               "AND (status = 'posted' OR (unallocated = 0 AND refunded = 0))")
    op.execute(RECEIPT_CHANGE_FN)
    op.create_unique_constraint("uq_invoice_lines_tenant_id", "invoice_lines", ["tenant_id", "id"])
    op.create_table('credit_notes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('so_id', sa.Integer(), nullable=False),
    sa.Column('invoice_id', sa.Integer(), nullable=False),
    sa.Column('return_id', sa.Integer(), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('note_date', sa.Date(), nullable=False),
    sa.Column('tax_mode', sa.String(length=4), nullable=False),
    sa.Column('place_of_supply', sa.String(length=2), nullable=True),
    sa.Column('supply', sa.String(length=5), nullable=True),
    sa.Column('net_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('sgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('igst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('tax_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('reason', sa.String(length=200), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('seller_name', sa.String(length=200), nullable=False),
    sa.Column('seller_address', sa.String(length=500), nullable=True),
    sa.Column('seller_gstin', sa.String(length=15), nullable=True),
    sa.Column('seller_state', sa.String(length=2), nullable=True),
    sa.Column('buyer_name', sa.String(length=200), nullable=False),
    sa.Column('buyer_address', sa.String(length=500), nullable=True),
    sa.Column('buyer_gstin', sa.String(length=15), nullable=True),
    sa.Column('buyer_state', sa.String(length=2), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(tax_mode = 'flat') = (place_of_supply IS NULL) AND (place_of_supply IS NULL) = (supply IS NULL)", name='ck_credit_notes_gst'),
    sa.CheckConstraint("place_of_supply IN ('01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12', '13', '14', '15', '16', '17', '18', '19', '20', '21', '22', '23', '24', '26', '27', '29', '30', '31', '32', '33', '34', '35', '36', '37', '38', '97')", name='ck_credit_notes_place_of_supply'),
    sa.CheckConstraint("supply IN ('intra', 'inter')", name='ck_credit_notes_supply'),
    sa.CheckConstraint("tax_mode IN ('flat', 'line')", name='ck_credit_notes_tax_mode'),
    sa.CheckConstraint("total = net_total + tax_total AND cgst_total = sgst_total AND net_total >= 0 AND tax_total >= 0 AND cgst_total >= 0 AND igst_total >= 0 AND ((tax_mode = 'line' AND tax_total = cgst_total + sgst_total + igst_total) OR (tax_mode = 'flat' AND cgst_total = 0 AND igst_total = 0))", name='ck_credit_notes_amounts'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_credit_notes_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['partners.tenant_id', 'partners.id'], name='fk_credit_notes_customer_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_credit_notes_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name='fk_credit_notes_invoice_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_id'], ['sales_returns.tenant_id', 'sales_returns.id'], name='fk_credit_notes_return_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_id'], ['sales_orders.tenant_id', 'sales_orders.id'], name='fk_credit_notes_so_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_credit_notes_entry_id'),
    sa.UniqueConstraint('return_id', name='uq_credit_notes_return_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_credit_notes_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_credit_notes_customer', 'credit_notes', ['tenant_id', 'customer_id'], unique=False)
    op.create_index('ix_credit_notes_date', 'credit_notes', ['tenant_id', 'note_date'], unique=False)
    op.create_index('ix_credit_notes_invoice', 'credit_notes', ['tenant_id', 'invoice_id'], unique=False)
    op.create_index('ix_credit_notes_so', 'credit_notes', ['tenant_id', 'so_id'], unique=False)
    op.create_table('credit_note_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('credit_note_id', sa.Integer(), nullable=False),
    sa.Column('invoice_line_id', sa.Integer(), nullable=False),
    sa.Column('return_line_id', sa.Integer(), nullable=False),
    sa.Column('item_id', sa.Integer(), nullable=False),
    sa.Column('description', sa.String(length=200), nullable=False),
    sa.Column('uom', sa.String(length=10), nullable=False),
    sa.Column('hsn_code', sa.String(length=8), nullable=True),
    sa.Column('gst_rate', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
    sa.Column('unit_price', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('taxable_value', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cgst', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('sgst', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('igst', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('tax', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.CheckConstraint("(gst_rate IS NULL) = (cgst IS NULL) AND (gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL) AND (gst_rate IS NULL OR (tax = cgst + sgst + igst AND cgst = sgst AND (cgst = 0 OR igst = 0)))", name='ck_credit_note_lines_gst'),
    sa.CheckConstraint('gst_rate >= 0 AND gst_rate <= 40', name='ck_credit_note_lines_gst_rate'),
    sa.CheckConstraint("hsn_code ~ '^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$'", name='ck_credit_note_lines_hsn_code'),
    sa.CheckConstraint('qty > 0', name='ck_credit_note_lines_qty'),
    sa.CheckConstraint('taxable_value >= 0 AND tax >= 0', name='ck_credit_note_lines_amounts'),
    sa.ForeignKeyConstraint(['tenant_id', 'credit_note_id'], ['credit_notes.tenant_id', 'credit_notes.id'], name='fk_credit_note_lines_credit_note_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_line_id'], ['invoice_lines.tenant_id', 'invoice_lines.id'], name='fk_credit_note_lines_invoice_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_credit_note_lines_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'return_line_id'], ['sales_return_lines.tenant_id', 'sales_return_lines.id'], name='fk_credit_note_lines_return_line_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('return_line_id', name='uq_credit_note_lines_return_line_id')
    )
    op.create_index('ix_credit_note_lines_invoice_line', 'credit_note_lines', ['tenant_id', 'invoice_line_id'], unique=False)
    op.create_index('ix_credit_note_lines_note', 'credit_note_lines', ['tenant_id', 'credit_note_id'], unique=False)
    op.create_table('customer_refunds',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('receipt_id', sa.Integer(), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('refund_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('reference', sa.String(length=50), nullable=True),
    sa.Column('reason', sa.String(length=200), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("method IN ('cash', 'bank', 'upi', 'cheque', 'card', 'other')", name='ck_customer_refunds_method'),
    sa.CheckConstraint('amount > 0', name='ck_customer_refunds_amount'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_customer_refunds_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['partners.tenant_id', 'partners.id'], name='fk_customer_refunds_customer_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_customer_refunds_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'receipt_id'], ['customer_receipts.tenant_id', 'customer_receipts.id'], name='fk_customer_refunds_receipt_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_customer_refunds_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_customer_refunds_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_customer_refunds_receipt', 'customer_refunds', ['tenant_id', 'receipt_id'], unique=False)
    for t in ("credit_notes", "credit_note_lines", "customer_refunds"):
        for statement in FORBID.format(t=t).split("\n"):
            op.execute(statement)
    op.execute(NOTE_FN)
    op.execute("CREATE TRIGGER trg_credit_notes_check BEFORE INSERT ON credit_notes FOR EACH ROW "
               "EXECUTE FUNCTION erp_credit_note_check()")
    op.execute(NOTE_LINE_FN)
    op.execute("CREATE TRIGGER trg_credit_note_lines_check BEFORE INSERT ON credit_note_lines FOR EACH ROW "
               "EXECUTE FUNCTION erp_credit_note_line_check()")
    op.execute(REFUND_FN)
    op.execute("CREATE TRIGGER trg_customer_refunds_check BEFORE INSERT ON customer_refunds FOR EACH ROW "
               "EXECUTE FUNCTION erp_customer_refund_check()")
    op.execute(RETURN_CHANGE_FN)


def downgrade() -> None:
    c = op.get_bind()
    c.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))       # as upgrade: no pending trigger events before ALTER
    found = c.execute(sa.text(
        "SELECT tenant_id, count(*) FROM journal_entries WHERE ref_type IN ('CREDIT_NOTE', 'REFUND') "
        "GROUP BY tenant_id ORDER BY tenant_id")).all()
    found += c.execute(sa.text("SELECT tenant_id, count(*) FROM credit_notes GROUP BY tenant_id UNION ALL "
                               "SELECT tenant_id, count(*) FROM customer_refunds GROUP BY tenant_id")).all()
    if found:
        raise RuntimeError("credit notes or refunds posted since 1.7, which the earlier schema cannot read: " +
                           ", ".join(f"{n} rows of company {t}" for t, n in found) + ". Nothing was changed.")
    op.execute(RETURN_CHANGE_FN_BEFORE)
    op.drop_index('ix_customer_refunds_receipt', table_name='customer_refunds')
    op.drop_table('customer_refunds')              # their triggers go with them
    op.drop_index('ix_credit_note_lines_note', table_name='credit_note_lines')
    op.drop_index('ix_credit_note_lines_invoice_line', table_name='credit_note_lines')
    op.drop_table('credit_note_lines')
    for ix in ('ix_credit_notes_so', 'ix_credit_notes_invoice', 'ix_credit_notes_date', 'ix_credit_notes_customer'):
        op.drop_index(ix, table_name='credit_notes')
    op.drop_table('credit_notes')
    for fn in ("erp_customer_refund_check", "erp_credit_note_line_check", "erp_credit_note_check"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_constraint("uq_invoice_lines_tenant_id", "invoice_lines", type_="unique")
    op.execute(RECEIPT_CHANGE_FN_BEFORE)
    op.drop_constraint("ck_customer_receipts_amounts", "customer_receipts", type_="check")
    op.create_check_constraint("ck_customer_receipts_amounts", "customer_receipts", RECEIPTS_CHECK)
    op.drop_column('customer_receipts', 'refunded')
    op.drop_constraint("ck_sales_orders_paid", "sales_orders", type_="check")
    op.create_check_constraint("ck_sales_orders_paid", "sales_orders", ORDERS_CHECK)
    op.drop_column('sales_orders', 'credited')
    op.drop_constraint("ck_invoice_balances_allocated", "invoice_balances", type_="check")
    op.create_check_constraint("ck_invoice_balances_allocated", "invoice_balances", BALANCES_CHECK)
    op.drop_column('invoice_balances', 'credited')
    op.drop_constraint("ck_receipt_allocations_kind", "receipt_allocations", type_="check")
    op.create_check_constraint("ck_receipt_allocations_kind", "receipt_allocations", _in("kind", KINDS))
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _in("ref_type", JOURNAL_REF_TYPES))
    c.execute(sa.text("DELETE FROM doc_counters WHERE prefix LIKE 'CN-%' OR prefix LIKE 'RF-%'"))
    c.execute(sa.text("DELETE FROM accounts a WHERE a.code = '4100' AND a.name = 'Sales Returns' AND NOT EXISTS "
                      "(SELECT 1 FROM journal_lines l WHERE l.account_id = a.id)"))
