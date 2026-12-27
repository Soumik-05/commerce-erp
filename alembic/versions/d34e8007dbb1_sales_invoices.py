"""sales invoices

Roadmap 1.5: tax invoices as documents. invoices and invoice_lines (append-only: an invoice is never changed; a credit
note corrects it, 1.7): numbered INV-26-27-000001 per company and financial year (16 characters, rule 46), dated,
due its date plus the customer's payment terms, the seller and the buyer frozen, each line billing exactly one posted
shipment line once (UNIQUE, and a trigger checking its quantity, order line and shipment), and a shipment with
invoiced lines can no longer be reversed (a trigger).

Existing data: every order invoiced before 1.5 (status invoiced or paid, with its one INVOICE entry) gets one invoice
for that entry, its lines one per posted shipment line, taxed by 1.5's rule (each line taxed as its order line was;
the last shipment of a line takes the rest of the line's frozen tax; a flat order's own rate, the last line taking the
rest of the order's net and tax), so the invoice equals its entry; dated the entry's date, numbered per company and
year in (date, entry) order, the counters set. An invoiced order with nothing due becomes paid (R25).

Refused, listed, with nothing changed: an invoiced or paid order without exactly one INVOICE entry, an INVOICE entry on
an order neither invoiced nor paid, an entry whose receivables debit is not the order's total, or an order whose
posted shipments do not ship every line's quantity. The downgrade refuses while an order has more than one invoice or
an invoice on an order neither invoiced nor paid (what the earlier schema cannot hold).

Revision ID: d34e8007dbb1
Revises: c971c9c9199f
Create Date: 2026-12-17 10:00:00.000000

"""
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd34e8007dbb1'
down_revision: Union[str, Sequence[str], None] = 'c971c9c9199f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# ---- copied here so this migration never changes (app.core.gst, app.core.numbering, roadmap 1.5's rule)
CENT, ZERO = Decimal("0.01"), Decimal("0.00")


def _paisa(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def _split(qty: Decimal, price: Decimal, rate: Decimal, kind: str) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    taxable = _paisa(qty * price)
    if kind == "intra":
        half = _paisa(taxable * rate / 200)
        return taxable, half, half, ZERO
    return taxable, ZERO, ZERO, _paisa(taxable * rate / 100)


def _fy_short(d) -> str:
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
SHIPPED_FN = """CREATE FUNCTION erp_invoice_line_shipped() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE s record; inv_so integer;
BEGIN
    SELECT sl.qty, sl.so_line_id, sh.status, sh.so_id INTO s FROM shipment_lines sl
      JOIN shipments sh ON sh.tenant_id = sl.tenant_id AND sh.id = sl.shipment_id
     WHERE sl.tenant_id = NEW.tenant_id AND sl.id = NEW.shipment_line_id;
    SELECT so_id INTO inv_so FROM invoices WHERE tenant_id = NEW.tenant_id AND id = NEW.invoice_id;
    IF s.qty IS DISTINCT FROM NEW.qty OR s.so_line_id IS DISTINCT FROM NEW.so_line_id OR s.status <> 'posted'
       OR s.so_id IS DISTINCT FROM inv_so THEN
        RAISE EXCEPTION 'invoice line for shipment line % must bill exactly its posted quantity, of its own order line',
            NEW.shipment_line_id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
NOT_INVOICED_FN = """CREATE FUNCTION erp_shipment_not_invoiced() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM invoice_lines il JOIN shipment_lines sl ON sl.tenant_id = il.tenant_id
                  AND sl.id = il.shipment_line_id WHERE sl.tenant_id = NEW.tenant_id AND sl.shipment_id = NEW.id) THEN
        RAISE EXCEPTION 'shipment % is invoiced: it is not reversed (a credit note corrects it)', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def _plan(c) -> tuple[list[str], list[dict]]:
    """(problems, invoices to write): one invoice per order invoiced before 1.5, for its one INVOICE entry."""
    problems, plan = [], []
    orders = c.execute(sa.text(
        "SELECT so.id, so.tenant_id, so.number, so.status, so.net_total, so.tax_total, so.tax_mode, so.supply, "
        "so.place_of_supply, so.customer_id, so.customer_gstin FROM sales_orders so WHERE so.status IN ('invoiced', 'paid') "
        "OR EXISTS (SELECT 1 FROM journal_entries je WHERE je.tenant_id = so.tenant_id AND je.ref_type = 'INVOICE' "
        "AND je.ref_id = so.id) ORDER BY so.tenant_id, so.id")).mappings().all()
    for so in orders:
        name = f"{so['number']} of company {so['tenant_id']}"
        entries = c.execute(sa.text("SELECT id, entry_date, user_id FROM journal_entries WHERE tenant_id = :t AND "
                                    "ref_type = 'INVOICE' AND ref_id = :s AND reverses_id IS NULL ORDER BY id"),
                            {"t": so["tenant_id"], "s": so["id"]}).mappings().all()
        if so["status"] not in ("invoiced", "paid"):
            problems.append(f"{name} has an invoice entry but is {so['status']}")
            continue
        if len(entries) != 1:
            problems.append(f"{name} is {so['status']} with {len(entries)} invoice entries")
            continue
        entry = entries[0]
        gross = so["net_total"] + so["tax_total"]
        debit = c.execute(sa.text("SELECT COALESCE(sum(jl.debit), 0) FROM journal_lines jl JOIN accounts a ON "
                                  "a.tenant_id = jl.tenant_id AND a.id = jl.account_id WHERE jl.tenant_id = :t AND "
                                  "jl.entry_id = :e AND a.code = '1100'"), {"t": so["tenant_id"], "e": entry["id"]}).scalar()
        if Decimal(debit) != gross:
            problems.append(f"{name}: its invoice entry debits {debit} to receivables, not its total {gross}")
            continue
        lines = {r["id"]: r for r in c.execute(sa.text(
            "SELECT l.id, l.item_id, l.qty, l.unit_price, l.hsn_code, l.gst_rate, i.name AS item, i.uom FROM so_lines l "
            "JOIN items i ON i.tenant_id = l.tenant_id AND i.id = l.item_id WHERE l.tenant_id = :t AND l.so_id = :s "
            "ORDER BY l.id"), {"t": so["tenant_id"], "s": so["id"]}).mappings().all()}
        shipped = c.execute(sa.text(
            "SELECT sl.id, sl.so_line_id, sl.qty FROM shipment_lines sl JOIN shipments sh ON sh.tenant_id = sl.tenant_id "
            "AND sh.id = sl.shipment_id WHERE sh.tenant_id = :t AND sh.so_id = :s AND sh.status = 'posted' "
            "ORDER BY sh.id, sl.id"), {"t": so["tenant_id"], "s": so["id"]}).mappings().all()
        covered = defaultdict(lambda: ZERO)
        for sl in shipped:
            covered[sl["so_line_id"]] += sl["qty"]
        if any(covered[i] != ln["qty"] for i, ln in lines.items()):
            problems.append(f"{name}: its posted shipments do not ship every line's quantity")
            continue
        out, left = [], {i: ln["qty"] for i, ln in lines.items()}
        sums = defaultdict(lambda: [ZERO, ZERO, ZERO, ZERO])     # per order line: taxable, cgst, sgst, igst so far
        for sl in shipped:
            ol = lines[sl["so_line_id"]]
            left[ol["id"]] -= sl["qty"]
            row = {"so_line_id": ol["id"], "shipment_line_id": sl["id"], "item_id": ol["item_id"], "description": ol["item"],
                   "uom": ol["uom"], "qty": sl["qty"], "unit_price": ol["unit_price"]}
            if so["tax_mode"] == "flat":
                taxable = _paisa(sl["qty"] * ol["unit_price"])
                tax = _paisa(taxable * so["tax_total"] / so["net_total"]) if so["net_total"] else ZERO
                out.append({**row, "hsn_code": None, "gst_rate": None, "taxable_value": taxable, "cgst": None,
                            "sgst": None, "igst": None, "tax": tax})
                continue
            if left[ol["id"]] == 0:                           # the last shipment of the line takes the rest
                target = _split(ol["qty"], ol["unit_price"], ol["gst_rate"], so["supply"])
                amounts = [t - s for t, s in zip(target, sums[ol["id"]])]
            else:
                amounts = list(_split(sl["qty"], ol["unit_price"], ol["gst_rate"], so["supply"]))
            sums[ol["id"]] = [s + a for s, a in zip(sums[ol["id"]], amounts)]
            out.append({**row, "hsn_code": ol["hsn_code"], "gst_rate": ol["gst_rate"], "taxable_value": amounts[0],
                        "cgst": amounts[1], "sgst": amounts[2], "igst": amounts[3], "tax": sum(amounts[1:], ZERO)})
        if so["tax_mode"] == "flat" and out:                  # the order's agreed net and tax, to the paisa
            out[-1]["taxable_value"] += so["net_total"] - sum((r["taxable_value"] for r in out), ZERO)
            out[-1]["tax"] += so["tax_total"] - sum((r["tax"] for r in out), ZERO)
        net = sum((r["taxable_value"] for r in out), ZERO)
        tax = sum((r["tax"] for r in out), ZERO)
        if net + tax != gross:
            problems.append(f"{name}: its lines come to {net + tax}, not {gross}")
            continue
        plan.append({"so": so, "entry": entry, "lines": out, "net": net, "tax": tax,
                     "split": {p: sum((r[p] or ZERO for r in out), ZERO) for p in ("cgst", "sgst", "igst")}})
    return problems, plan


def _backfill(c, plan: list[dict]) -> None:
    counters: dict[tuple[int, str], int] = defaultdict(int)
    for inv in sorted(plan, key=lambda i: (i["so"]["tenant_id"], i["entry"]["entry_date"], i["entry"]["id"])):
        so, entry = inv["so"], inv["entry"]
        series = (so["tenant_id"], f"INV-{_fy_short(entry['entry_date'])}")
        counters[series] += 1
        seller = c.execute(sa.text("SELECT name, address, gstin, gst_state_code FROM tenants WHERE id = :t"),
                           {"t": so["tenant_id"]}).one()
        buyer = c.execute(sa.text("SELECT name, address, gstin, state_code, payment_terms_days FROM partners WHERE "
                                  "tenant_id = :t AND id = :p"), {"t": so["tenant_id"], "p": so["customer_id"]}).one()
        invoice_id = c.execute(sa.text(
            "INSERT INTO invoices (tenant_id, number, so_id, customer_id, invoice_date, due_date, tax_mode, place_of_supply, "
            "supply, net_total, cgst_total, sgst_total, igst_total, tax_total, total, entry_id, seller_name, seller_address, "
            "seller_gstin, seller_state, buyer_name, buyer_address, buyer_gstin, buyer_state, created_by, created_at) VALUES "
            "(:t, :number, :so, :customer, :day, :due, :mode, :pos, :supply, :net, :cgst, :sgst, :igst, :tax, :total, :entry, "
            ":sn, :sa, :sg, :ss, :bn, :ba, :bg, :bs, :by, now()) RETURNING id"),
            {"t": so["tenant_id"], "number": f"{series[1]}-{counters[series]:06d}", "so": so["id"],
             "customer": so["customer_id"], "day": entry["entry_date"],
             "due": entry["entry_date"] + timedelta(days=buyer.payment_terms_days), "mode": so["tax_mode"],
             "pos": so["place_of_supply"], "supply": so["supply"], "net": inv["net"], "cgst": inv["split"]["cgst"],
             "sgst": inv["split"]["sgst"], "igst": inv["split"]["igst"], "tax": inv["tax"], "total": inv["net"] + inv["tax"],
             "entry": entry["id"], "sn": seller.name, "sa": seller.address, "sg": seller.gstin, "ss": seller.gst_state_code,
             "bn": buyer.name, "ba": buyer.address,
             "bg": so["customer_gstin"] if so["tax_mode"] == "line" else buyer.gstin, "bs": buyer.state_code,
             "by": entry["user_id"]}).scalar()
        for r in inv["lines"]:
            c.execute(sa.text(
                "INSERT INTO invoice_lines (tenant_id, invoice_id, so_line_id, shipment_line_id, item_id, description, uom, "
                "hsn_code, gst_rate, qty, unit_price, taxable_value, cgst, sgst, igst, tax) VALUES (:t, :i, :sol, :shl, :item, "
                ":d, :u, :hsn, :rate, :qty, :price, :taxable, :cgst, :sgst, :igst, :tax)"),
                {"t": so["tenant_id"], "i": invoice_id, "sol": r["so_line_id"], "shl": r["shipment_line_id"],
                 "item": r["item_id"], "d": r["description"], "u": r["uom"], "hsn": r["hsn_code"], "rate": r["gst_rate"],
                 "qty": r["qty"], "price": r["unit_price"], "taxable": r["taxable_value"], "cgst": r["cgst"],
                 "sgst": r["sgst"], "igst": r["igst"], "tax": r["tax"]})
    for (tenant, prefix), last in counters.items():
        c.execute(sa.text("INSERT INTO doc_counters (tenant_id, prefix, last) VALUES (:t, :p, :n)"),
                  {"t": tenant, "p": prefix, "n": last})


def upgrade() -> None:
    c = op.get_bind()
    problems, plan = _plan(c)
    if problems:
        raise RuntimeError("orders whose invoices cannot be recorded: " + "; ".join(problems) +
                           ". Nothing was changed.")
    op.create_unique_constraint("uq_shipment_lines_tenant_id", "shipment_lines", ["tenant_id", "id"])
    op.create_table('invoices',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('so_id', sa.Integer(), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('invoice_date', sa.Date(), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=False),
    sa.Column('tax_mode', sa.String(length=4), nullable=False),
    sa.Column('place_of_supply', sa.String(length=2), nullable=True),
    sa.Column('supply', sa.String(length=5), nullable=True),
    sa.Column('net_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('cgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('sgst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('igst_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('tax_total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=False),
    sa.Column('seller_name', sa.String(length=200), nullable=False),
    sa.Column('seller_address', sa.String(length=500), nullable=True),
    sa.Column('seller_gstin', sa.String(length=15), nullable=True),
    sa.Column('seller_state', sa.String(length=2), nullable=True),
    sa.Column('buyer_name', sa.String(length=200), nullable=False),
    sa.Column('buyer_address', sa.String(length=500), nullable=True),
    sa.Column('buyer_gstin', sa.String(length=15), nullable=True),
    sa.Column('buyer_state', sa.String(length=2), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("(tax_mode = 'flat') = (place_of_supply IS NULL) AND (place_of_supply IS NULL) = (supply IS NULL)", name='ck_invoices_gst'),
    sa.CheckConstraint("place_of_supply IN ('01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12', '13', '14', '15', '16', '17', '18', '19', '20', '21', '22', '23', '24', '26', '27', '29', '30', '31', '32', '33', '34', '35', '36', '37', '38', '97')", name='ck_invoices_place_of_supply'),
    sa.CheckConstraint("supply IN ('intra', 'inter')", name='ck_invoices_supply'),
    sa.CheckConstraint("tax_mode IN ('flat', 'line')", name='ck_invoices_tax_mode'),
    sa.CheckConstraint("total = net_total + tax_total AND cgst_total = sgst_total AND net_total >= 0 AND tax_total >= 0 AND cgst_total >= 0 AND igst_total >= 0 AND ((tax_mode = 'line' AND tax_total = cgst_total + sgst_total + igst_total) OR (tax_mode = 'flat' AND cgst_total = 0 AND igst_total = 0))", name='ck_invoices_amounts'),
    sa.CheckConstraint('due_date >= invoice_date', name='ck_invoices_due_date'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_invoices_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['partners.tenant_id', 'partners.id'], name='fk_invoices_customer_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_invoices_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_id'], ['sales_orders.tenant_id', 'sales_orders.id'], name='fk_invoices_so_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_invoices_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_invoices_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_invoices_customer', 'invoices', ['tenant_id', 'customer_id'], unique=False)
    op.create_index('ix_invoices_date', 'invoices', ['tenant_id', 'invoice_date'], unique=False)
    op.create_index('ix_invoices_so', 'invoices', ['tenant_id', 'so_id'], unique=False)
    op.create_table('invoice_lines',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('invoice_id', sa.Integer(), nullable=False),
    sa.Column('so_line_id', sa.Integer(), nullable=False),
    sa.Column('shipment_line_id', sa.Integer(), nullable=False),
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
    sa.CheckConstraint("hsn_code ~ '^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$'", name='ck_invoice_lines_hsn_code'),
    sa.CheckConstraint('(gst_rate IS NULL) = (cgst IS NULL) AND (gst_rate IS NULL) = (sgst IS NULL) AND (gst_rate IS NULL) = (igst IS NULL) AND (gst_rate IS NULL OR (tax = cgst + sgst + igst AND cgst = sgst AND (cgst = 0 OR igst = 0)))', name='ck_invoice_lines_gst'),
    sa.CheckConstraint('gst_rate >= 0 AND gst_rate <= 40', name='ck_invoice_lines_gst_rate'),
    sa.CheckConstraint('qty > 0', name='ck_invoice_lines_qty'),
    sa.CheckConstraint('taxable_value >= 0 AND tax >= 0', name='ck_invoice_lines_amounts'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name='fk_invoice_lines_invoice_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'], name='fk_invoice_lines_item_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'shipment_line_id'], ['shipment_lines.tenant_id', 'shipment_lines.id'], name='fk_invoice_lines_shipment_line_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'so_line_id'], ['so_lines.tenant_id', 'so_lines.id'], name='fk_invoice_lines_so_line_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('shipment_line_id', name='uq_invoice_lines_shipment_line_id')
    )
    op.create_index('ix_invoice_lines_invoice', 'invoice_lines', ['tenant_id', 'invoice_id'], unique=False)
    op.create_index('ix_invoice_lines_so_line', 'invoice_lines', ['tenant_id', 'so_line_id'], unique=False)
    for t in ("invoices", "invoice_lines"):
        for statement in FORBID.format(t=t).split("\n"):
            op.execute(statement)
    op.execute(SHIPPED_FN)
    op.execute("CREATE TRIGGER trg_invoice_lines_shipped BEFORE INSERT ON invoice_lines FOR EACH ROW "
               "EXECUTE FUNCTION erp_invoice_line_shipped()")
    op.execute(NOT_INVOICED_FN)
    op.execute("CREATE TRIGGER trg_shipments_invoiced BEFORE UPDATE OF status ON shipments FOR EACH ROW "
               "WHEN (NEW.status = 'reversed' AND OLD.status <> 'reversed') EXECUTE FUNCTION erp_shipment_not_invoiced()")
    _backfill(c, plan)
    c.execute(sa.text("UPDATE sales_orders SET status = 'paid' WHERE status = 'invoiced' AND paid = net_total + tax_total"))


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text(
        "SELECT so.tenant_id, so.number FROM sales_orders so JOIN invoices i ON i.tenant_id = so.tenant_id AND "
        "i.so_id = so.id GROUP BY so.tenant_id, so.id, so.number, so.status HAVING count(*) > 1 OR "
        "so.status NOT IN ('invoiced', 'paid') ORDER BY so.tenant_id, so.id")).all()
    if found:
        raise RuntimeError("sales orders with invoices the earlier schema cannot hold (several, or not fully invoiced): " +
                           ", ".join(f"{n} of company {t}" for t, n in found) + ". Nothing was changed.")
    op.execute("DROP TRIGGER IF EXISTS trg_shipments_invoiced ON shipments")
    op.execute("DROP FUNCTION IF EXISTS erp_shipment_not_invoiced()")
    op.execute("DROP TRIGGER IF EXISTS trg_invoice_lines_shipped ON invoice_lines")
    op.execute("DROP FUNCTION IF EXISTS erp_invoice_line_shipped()")
    op.drop_index('ix_invoice_lines_so_line', table_name='invoice_lines')
    op.drop_index('ix_invoice_lines_invoice', table_name='invoice_lines')
    op.drop_table('invoice_lines')
    op.drop_index('ix_invoices_so', table_name='invoices')
    op.drop_index('ix_invoices_date', table_name='invoices')
    op.drop_index('ix_invoices_customer', table_name='invoices')
    op.drop_table('invoices')
    op.drop_constraint("uq_shipment_lines_tenant_id", "shipment_lines", type_="unique")
    c.execute(sa.text("DELETE FROM doc_counters WHERE prefix LIKE 'INV-%'"))
