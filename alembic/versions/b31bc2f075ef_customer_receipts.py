"""customer receipts

Roadmap 1.6: money from customers as receipt documents, applied to invoices. customer_receipts (numbered
RC-26-27-000001 per company and financial year; only status and unallocated change, a trigger refuses any other change,
and a deferred trigger a receipt committed without its journal entry), receipt_allocations (append-only: an allocation,
or the undoing of one, once and exactly, of the same receipt and invoice, the invoice the receipt's customer's and dated
on or before it: a trigger), invoice_balances (what is paid on each invoice, never more than its total: a CHECK; its
total kept the invoice's by a trigger). Every company gets 2300 Customer Advances (liability); journal entries get the
ref type RECEIPT.

Existing data: every invoice gets its balance row. Every customer payment (a PAYMENT entry, ref the order) becomes a
receipt of the order's customer, dated and posted by its entry (kept as it is: journals never change), method other,
numbered per company and year in (date, entry) order, the counters set; it is applied to its order's invoices oldest
first (invoice date, id; only those dated on or before it), replaying the payments and their reversals in date order,
and a reversed payment becomes a reversed receipt whose allocations were undone on the reversal's date. No advances:
2300 starts at 0, and every order's paid is what is allocated to its invoices.

Refused, listed, with nothing changed: a company with an account 2300 of another type; a payment entry that is not
exactly Dr 1000 / Cr 1100 of one positive amount, or whose order is missing; a payment its order's invoices dated on or
before it cannot hold; an order whose standing payments are not its paid. The downgrade refuses while any RECEIPT entry
exists (receipts posted since 1.6, which the earlier schema cannot read).

Revision ID: b31bc2f075ef
Revises: e1b64841bcd6
Create Date: 2026-12-28 09:00:00.000000

"""
from collections import defaultdict
from decimal import Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b31bc2f075ef'
down_revision: Union[str, Sequence[str], None] = 'e1b64841bcd6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ZERO = Decimal("0.00")
REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT")


def _ref_check(types) -> str:
    return "ref_type IN (" + ", ".join(f"'{t}'" for t in types) + ")"


def _fy_short(d) -> str:       # copied (app.core.numbering.fy_short) so this migration never changes
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
ALLOCATION_FN = """CREATE FUNCTION erp_receipt_allocation_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r record; i record; o record;
BEGIN
    SELECT customer_id, receipt_date INTO r FROM customer_receipts WHERE tenant_id = NEW.tenant_id AND id = NEW.receipt_id;
    SELECT customer_id, invoice_date INTO i FROM invoices WHERE tenant_id = NEW.tenant_id AND id = NEW.invoice_id;
    IF r.customer_id IS DISTINCT FROM i.customer_id OR NEW.allocation_date < i.invoice_date
       OR NEW.allocation_date < r.receipt_date THEN
        RAISE EXCEPTION 'allocation % must apply a receipt to its own customer''s invoice, dated on or after both', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reverses_id IS NOT NULL THEN
        SELECT receipt_id, invoice_id, amount, kind, allocation_date INTO o FROM receipt_allocations
         WHERE tenant_id = NEW.tenant_id AND id = NEW.reverses_id;
        IF o.kind IS DISTINCT FROM 'allocation' OR o.receipt_id <> NEW.receipt_id OR o.invoice_id <> NEW.invoice_id
           OR o.amount <> -NEW.amount OR NEW.allocation_date < o.allocation_date THEN
            RAISE EXCEPTION 'allocation % must undo allocation % exactly: same receipt and invoice, the opposite amount, '
                'not dated before it', NEW.id, NEW.reverses_id USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$"""
RECEIPT_CHANGE_FN = """CREATE FUNCTION erp_receipt_change() RETURNS trigger LANGUAGE plpgsql AS $$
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
RECEIPT_POSTED_FN = """CREATE FUNCTION erp_receipt_posted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM customer_receipts WHERE id = NEW.id AND entry_id IS NULL) THEN
        RAISE EXCEPTION 'customer receipt % has no journal entry', NEW.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$"""
BALANCE_TOTAL_FN = """CREATE FUNCTION erp_invoice_balance_total() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.total IS DISTINCT FROM (SELECT total FROM invoices WHERE tenant_id = NEW.tenant_id AND id = NEW.invoice_id) THEN
        RAISE EXCEPTION 'invoice balance of invoice % must have its invoice''s total', NEW.invoice_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def _plan(c) -> tuple[list[str], list[dict], dict]:
    """(problems, receipts to write in order, {invoice id: allocated at the end})."""
    problems = []
    pays = c.execute(sa.text(
        "SELECT je.id, je.tenant_id, je.ref_id AS so_id, je.entry_date, je.user_id, je.created_at, "
        "rv.id AS rev_id, rv.entry_date AS rev_date, rv.user_id AS rev_user, rv.created_at AS rev_at, "
        "(SELECT COALESCE(sum(l.debit), 0) FROM journal_lines l JOIN accounts a ON a.tenant_id = l.tenant_id "
        " AND a.id = l.account_id WHERE l.entry_id = je.id AND a.code = '1000') AS cash, "
        "(SELECT COALESCE(sum(l.credit), 0) FROM journal_lines l JOIN accounts a ON a.tenant_id = l.tenant_id "
        " AND a.id = l.account_id WHERE l.entry_id = je.id AND a.code = '1100') AS ar, "
        "(SELECT count(*) FROM journal_lines l WHERE l.entry_id = je.id) AS n_lines "
        "FROM journal_entries je LEFT JOIN journal_entries rv ON rv.reverses_id = je.id "
        "WHERE je.ref_type = 'PAYMENT' AND je.reverses_id IS NULL ORDER BY je.tenant_id, je.entry_date, je.id")).mappings().all()
    orders = {(r.tenant_id, r.id): r for r in c.execute(sa.text(
        "SELECT tenant_id, id, number, customer_id, paid FROM sales_orders WHERE paid <> 0 OR id IN "
        "(SELECT ref_id FROM journal_entries WHERE ref_type = 'PAYMENT')"))}
    invoices = defaultdict(list)
    for i in c.execute(sa.text("SELECT tenant_id, id, so_id, invoice_date, total FROM invoices "
                               "ORDER BY tenant_id, so_id, invoice_date, id")).mappings():
        invoices[(i["tenant_id"], i["so_id"])].append(i)
    events = []
    for p in pays:
        so = orders.get((p["tenant_id"], p["so_id"]))
        name = f"payment entry {p['id']} of company {p['tenant_id']}"
        if so is None:
            problems.append(f"{name}: its sales order {p['so_id']} is missing")
            continue
        if p["n_lines"] != 2 or p["cash"] != p["ar"] or p["cash"] <= 0:
            problems.append(f"{name} ({so.number}) is not Dr 1000 / Cr 1100 of one positive amount")
            continue
        events.append((p["entry_date"], p["id"], "pay", p))
        if p["rev_id"] is not None:
            events.append((p["rev_date"], p["rev_id"], "reverse", p))
    allocated: dict[int, Decimal] = defaultdict(lambda: ZERO)
    rows: dict[int, list] = {}
    for day, _, what, p in sorted(events, key=lambda e: (e[3]["tenant_id"], e[0], e[1])):
        if what == "reverse":
            for inv_id, amount in rows.get(p["id"], []):
                allocated[inv_id] -= amount
            continue
        left, out = Decimal(p["cash"]), []
        for inv in invoices[(p["tenant_id"], p["so_id"])]:
            take = min(inv["total"] - allocated[inv["id"]], left)
            if inv["invoice_date"] > day or take <= 0:
                continue
            out.append((inv["id"], take))
            allocated[inv["id"]] += take
            left -= take
            if left == 0:
                break
        if left:
            so = orders[(p["tenant_id"], p["so_id"])]
            problems.append(f"payment entry {p['id']} of {so.number} of company {p['tenant_id']}: its order's invoices "
                            f"dated on or before {day} leave {left} of it with no invoice")
        rows[p["id"]] = out
    standing = defaultdict(lambda: ZERO)
    for p in pays:
        if p["rev_id"] is None and p["id"] in rows:
            standing[(p["tenant_id"], p["so_id"])] += Decimal(p["cash"])
    for key, so in orders.items():
        if standing[key] != so.paid:
            problems.append(f"{so.number} of company {key[0]}: paid {so.paid}, its standing payments {standing[key]}")
    plan = [{**p, "rows": rows[p["id"]], "customer_id": orders[(p["tenant_id"], p["so_id"])].customer_id}
            for p in pays if p["id"] in rows]
    return problems, plan, allocated


def _backfill(c, plan: list[dict], allocated: dict) -> None:
    c.execute(sa.text("INSERT INTO invoice_balances (tenant_id, invoice_id, total, allocated) "
                      "SELECT tenant_id, id, total, 0 FROM invoices"))
    counters: dict[tuple[int, str], int] = defaultdict(int)
    undo = []
    for p in plan:                                           # already in (company, date, entry) order
        series = (p["tenant_id"], f"RC-{_fy_short(p['entry_date'])}")
        counters[series] += 1
        receipt = c.execute(sa.text(
            "INSERT INTO customer_receipts (tenant_id, number, customer_id, receipt_date, amount, unallocated, method, "
            "reference, status, entry_id, created_by, created_at) VALUES (:t, :n, :cust, :d, :amount, 0, 'other', NULL, "
            ":status, :e, :by, :at) RETURNING id"),
            {"t": p["tenant_id"], "n": f"{series[1]}-{counters[series]:06d}", "cust": p["customer_id"],
             "d": p["entry_date"], "amount": p["cash"], "status": "reversed" if p["rev_id"] else "posted",
             "e": p["id"], "by": p["user_id"], "at": p["created_at"]}).scalar()
        for inv_id, amount in p["rows"]:
            row = c.execute(sa.text(
                "INSERT INTO receipt_allocations (tenant_id, receipt_id, invoice_id, kind, amount, allocation_date, "
                "created_by, created_at) VALUES (:t, :r, :i, 'allocation', :a, :d, :by, :at) RETURNING id"),
                {"t": p["tenant_id"], "r": receipt, "i": inv_id, "a": amount, "d": p["entry_date"], "by": p["user_id"],
                 "at": p["created_at"]}).scalar()
            if p["rev_id"]:
                undo.append({"t": p["tenant_id"], "r": receipt, "i": inv_id, "a": -amount, "d": p["rev_date"],
                             "rev": row, "by": p["rev_user"], "at": p["rev_at"]})
    for u in undo:
        c.execute(sa.text("INSERT INTO receipt_allocations (tenant_id, receipt_id, invoice_id, kind, amount, "
                          "allocation_date, reverses_id, created_by, created_at) VALUES (:t, :r, :i, 'receipt_reversal', "
                          ":a, :d, :rev, :by, :at)"), u)
    for inv_id, amount in allocated.items():
        if amount:
            c.execute(sa.text("UPDATE invoice_balances SET allocated = :a WHERE invoice_id = :i"), {"a": amount, "i": inv_id})
    for (tenant, prefix), last in counters.items():
        c.execute(sa.text("INSERT INTO doc_counters (tenant_id, prefix, last) VALUES (:t, :p, :n)"),
                  {"t": tenant, "p": prefix, "n": last})


def upgrade() -> None:
    c = op.get_bind()
    clash = c.execute(sa.text("SELECT tenant_id, type FROM accounts WHERE code = '2300' AND type <> 'liability' "
                              "ORDER BY tenant_id")).all()
    problems = [f"company {t} has an account 2300 of type {typ}" for t, typ in clash]
    found, plan, allocated = _plan(c)
    problems += found
    if problems:
        raise RuntimeError("customer payments that cannot become receipts: " + "; ".join(problems) +
                           ". Nothing was changed.")
    c.execute(sa.text("INSERT INTO accounts (tenant_id, code, name, type) SELECT t.id, '2300', 'Customer Advances', "
                      "'liability' FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.tenant_id = t.id "
                      "AND a.code = '2300')"))
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _ref_check(REF_TYPES + ("RECEIPT",)))
    op.create_table('customer_receipts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('customer_id', sa.Integer(), nullable=False),
    sa.Column('receipt_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('unallocated', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('reference', sa.String(length=50), nullable=True),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("amount > 0 AND unallocated >= 0 AND unallocated <= amount AND (status = 'posted' OR unallocated = 0)", name='ck_customer_receipts_amounts'),
    sa.CheckConstraint("method IN ('cash', 'bank', 'upi', 'cheque', 'card', 'other')", name='ck_customer_receipts_method'),
    sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_customer_receipts_status'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_customer_receipts_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'customer_id'], ['partners.tenant_id', 'partners.id'], name='fk_customer_receipts_customer_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_customer_receipts_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_customer_receipts_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_customer_receipts_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_customer_receipts_customer', 'customer_receipts', ['tenant_id', 'customer_id'], unique=False)
    op.create_index('ix_customer_receipts_date', 'customer_receipts', ['tenant_id', 'receipt_date'], unique=False)
    op.create_table('receipt_allocations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('receipt_id', sa.Integer(), nullable=False),
    sa.Column('invoice_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('allocation_date', sa.Date(), nullable=False),
    sa.Column('reverses_id', sa.Integer(), nullable=True),
    sa.Column('entry_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("amount <> 0 AND (kind = 'allocation') = (amount > 0) AND (kind = 'allocation') = (reverses_id IS NULL)", name='ck_receipt_allocations_amount'),
    sa.CheckConstraint("kind IN ('allocation', 'unallocation', 'receipt_reversal')", name='ck_receipt_allocations_kind'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_receipt_allocations_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_receipt_allocations_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name='fk_receipt_allocations_invoice_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'receipt_id'], ['customer_receipts.tenant_id', 'customer_receipts.id'], name='fk_receipt_allocations_receipt_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'reverses_id'], ['receipt_allocations.tenant_id', 'receipt_allocations.id'], name='fk_receipt_allocations_reverses_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reverses_id', name='uq_receipt_allocations_reverses_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_receipt_allocations_tenant_id')
    )
    op.create_index('ix_receipt_allocations_invoice', 'receipt_allocations', ['tenant_id', 'invoice_id'], unique=False)
    op.create_index('ix_receipt_allocations_receipt', 'receipt_allocations', ['tenant_id', 'receipt_id'], unique=False)
    op.create_table('invoice_balances',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('invoice_id', sa.Integer(), nullable=False),
    sa.Column('total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('allocated', sa.Numeric(precision=18, scale=2), server_default='0', nullable=False),
    sa.CheckConstraint('allocated >= 0 AND allocated <= total', name='ck_invoice_balances_allocated'),
    sa.ForeignKeyConstraint(['tenant_id', 'invoice_id'], ['invoices.tenant_id', 'invoices.id'], name='fk_invoice_balances_invoice_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'invoice_id', name='uq_invoice_balances_invoice')
    )
    for statement in FORBID.format(t="receipt_allocations").split("\n"):
        op.execute(statement)
    op.execute(ALLOCATION_FN)
    op.execute("CREATE TRIGGER trg_receipt_allocations_check BEFORE INSERT ON receipt_allocations FOR EACH ROW "
               "EXECUTE FUNCTION erp_receipt_allocation_check()")
    op.execute(RECEIPT_CHANGE_FN)
    op.execute("CREATE TRIGGER trg_customer_receipts_change BEFORE UPDATE ON customer_receipts FOR EACH ROW "
               "EXECUTE FUNCTION erp_receipt_change()")
    op.execute(RECEIPT_POSTED_FN)
    op.execute("CREATE CONSTRAINT TRIGGER trg_customer_receipts_posted AFTER INSERT OR UPDATE ON customer_receipts "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erp_receipt_posted()")
    op.execute(BALANCE_TOTAL_FN)
    op.execute("CREATE TRIGGER trg_invoice_balances_total BEFORE INSERT OR UPDATE OF total, invoice_id ON invoice_balances "
               "FOR EACH ROW EXECUTE FUNCTION erp_invoice_balance_total()")
    _backfill(c, plan, allocated)


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text("SELECT tenant_id, count(*) FROM journal_entries WHERE ref_type = 'RECEIPT' "
                              "GROUP BY tenant_id ORDER BY tenant_id")).all()
    if found:
        raise RuntimeError("receipt entries posted since 1.6, which the earlier schema cannot read: " +
                           ", ".join(f"{n} of company {t}" for t, n in found) + ". Nothing was changed.")
    op.drop_table('invoice_balances')             # their triggers go with them
    op.drop_index('ix_receipt_allocations_receipt', table_name='receipt_allocations')
    op.drop_index('ix_receipt_allocations_invoice', table_name='receipt_allocations')
    op.drop_table('receipt_allocations')
    op.drop_index('ix_customer_receipts_date', table_name='customer_receipts')
    op.drop_index('ix_customer_receipts_customer', table_name='customer_receipts')
    op.drop_table('customer_receipts')
    for fn in ("erp_invoice_balance_total", "erp_receipt_posted", "erp_receipt_change", "erp_receipt_allocation_check"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _ref_check(REF_TYPES))
    c.execute(sa.text("DELETE FROM doc_counters WHERE prefix LIKE 'RC-%'"))
    c.execute(sa.text("DELETE FROM accounts a WHERE a.code = '2300' AND a.name = 'Customer Advances' AND NOT EXISTS "
                      "(SELECT 1 FROM journal_lines l WHERE l.account_id = a.id)"))
