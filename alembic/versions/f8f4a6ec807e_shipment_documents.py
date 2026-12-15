"""shipment documents

Roadmap 1.3. Every shipment of a sales order is a document: shipments (number, order, warehouse, business date, cost of
goods sold, its journal entry, status posted or reversed, who posted it) and shipment_lines (order line, item, qty,
value, the stock movement that issued it). Their postings keep the order's refs (SO_SHIP, the order's id), as goods
receipts keep their PO's, so no stock movement or journal entry changes. so_lines gets shipped_qty (never above qty)
and the (tenant_id, id) key the lines' composite foreign key needs; doc_counters.prefix widens to 20 characters for
the yearly series (SH-2026-27).

Backfill: every SO_SHIP posting already made becomes a shipment, so each SO_SHIP stock movement and journal entry that is
not a reversal belongs to exactly one shipment. Until now an order shipped whole: one movement per line under the order
lock, and one entry. So an order's movements in id order, cut into runs of its line count, are its shipments, the k-th
run posted by its k-th entry; a run whose movements are reversed is a reversed shipment. Shipped, invoiced and paid
orders have their last run posted, and shipped_qty equal to qty. Numbers follow (date, first movement) per company and
financial year (April to March), and the counters continue from them.

Before changing anything it lists every order whose postings do not fit that shape, and stops: nothing is changed.

Revision ID: f8f4a6ec807e
Revises: 8f3a6b2c5d71
Create Date: 2026-12-16 18:00:00.000000

"""
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f8f4a6ec807e'
down_revision: Union[str, Sequence[str], None] = '8f3a6b2c5d71'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SHIPPED = ("shipped", "invoiced", "paid")


def fy_label(day) -> str:   # as app.core.numbering.fy_label (a migration never imports the app)
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _plan(c) -> tuple[list[str], list[dict]]:
    """(problems, shipments to write): each shipment a dict with its rows, lines matched and entry."""
    orders = {(r.tenant_id, r.id): r for r in c.execute(sa.text(
        "SELECT tenant_id, id, number, status FROM sales_orders"))}
    lines = defaultdict(list)
    for r in c.execute(sa.text("SELECT tenant_id, so_id, id, item_id, qty FROM so_lines ORDER BY id")):
        lines[(r.tenant_id, r.so_id)].append(r)
    moves = defaultdict(list)
    for r in c.execute(sa.text("""
            SELECT m.tenant_id, m.ref_id, m.id, m.item_id, m.warehouse_id, m.qty_delta, m.value_delta, m.user_id,
                   m.entry_date, m.created_at,
                   EXISTS (SELECT 1 FROM stock_ledger r WHERE r.reverses_id = m.id) AS reversed
            FROM stock_ledger m WHERE m.ref_type = 'SO_SHIP' AND m.reverses_id IS NULL ORDER BY m.id""")):
        moves[(r.tenant_id, r.ref_id)].append(r)
    entries = defaultdict(list)
    for r in c.execute(sa.text("""
            SELECT e.tenant_id, e.ref_id, e.id, e.entry_date,
                   EXISTS (SELECT 1 FROM journal_entries r WHERE r.reverses_id = e.id) AS reversed,
                   coalesce((SELECT sum(l.debit) FROM journal_lines l JOIN accounts a ON a.id = l.account_id
                             WHERE l.entry_id = e.id AND a.code = '5000'), 0) AS cogs
            FROM journal_entries e WHERE e.ref_type = 'SO_SHIP' AND e.reverses_id IS NULL ORDER BY e.id""")):
        entries[(r.tenant_id, r.ref_id)].append(r)

    problems, plan = [], []
    keys = sorted(set(moves) | set(entries) | {k for k, o in orders.items() if o.status in SHIPPED})
    for key in keys:
        so = orders.get(key)
        if so is None:
            problems.append(f"SO_SHIP postings of sales order {key[1]} of company {key[0]}, which does not exist")
            continue
        name = f"{so.number} of company {key[0]}"
        ls, ms, es = lines[key], moves[key], entries[key]
        if not ls or len(ms) % len(ls):
            problems.append(f"{name}: {len(ms)} shipment movements for {len(ls)} lines")
            continue
        runs = [ms[i:i + len(ls)] for i in range(0, len(ms), len(ls))]
        if len(runs) != len(es):
            problems.append(f"{name}: {len(runs)} shipments of stock but {len(es)} shipment entries")
            continue
        found, before = list(zip(runs, es)), len(problems)
        for k, (run, entry) in enumerate(found, 1):
            wrong = []
            if Counter((m.item_id, -m.qty_delta) for m in run) != Counter((ln.item_id, ln.qty) for ln in ls):
                wrong.append("items or quantities differ from the order's lines")
            if len({(m.warehouse_id, m.entry_date, m.user_id, m.reversed) for m in run}) != 1:
                wrong.append("its movements differ in warehouse, date, user or reversal")
            elif entry.entry_date != run[0].entry_date or entry.reversed != run[0].reversed:
                wrong.append("its entry differs in date or reversal")
            if entry.cogs != -sum((m.value_delta for m in run), Decimal("0")):
                wrong.append(f"its entry's cost of goods sold {entry.cogs} is not its stock value "
                             f"{-sum((m.value_delta for m in run), Decimal('0'))}")
            if wrong:
                problems.append(f"{name}, shipment {k}: " + ", ".join(wrong))
        if len(problems) > before:
            continue
        open_ = [k for k, (run, _) in enumerate(found) if not run[0].reversed]
        expected = [len(found) - 1] if so.status in SHIPPED else []
        if open_ != expected:
            problems.append(f"{name} ({so.status}): {len(open_)} shipments not reversed" +
                            (", not its last" if open_ and so.status in SHIPPED else ""))
            continue
        for run, entry in found:
            free, matched = list(ls), []
            for m in run:
                ln = next(ln for ln in free if ln.item_id == m.item_id and ln.qty == -m.qty_delta)
                free.remove(ln)
                matched.append((m, ln))
            plan.append({"tenant_id": key[0], "so_id": key[1], "run": run, "lines": matched, "entry": entry})
    return problems, plan


def upgrade() -> None:
    c = op.get_bind()
    problems, plan = _plan(c)
    if problems:
        raise RuntimeError("sales orders whose shipments cannot be recorded as shipment documents: " +
                           "; ".join(problems) + ". Nothing was changed.")

    op.alter_column('doc_counters', 'prefix', type_=sa.String(length=20), existing_type=sa.String(length=10),
                    existing_nullable=False)
    op.add_column('so_lines', sa.Column('shipped_qty', sa.Numeric(precision=18, scale=4), server_default='0',
                                        nullable=False))
    op.create_check_constraint('ck_so_lines_shipped', 'so_lines', 'shipped_qty >= 0 AND shipped_qty <= qty')
    op.create_unique_constraint('uq_so_lines_tenant_id', 'so_lines', ['tenant_id', 'id'])
    op.create_table(
        'shipments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('so_id', sa.Integer(), nullable=False),
        sa.Column('warehouse_id', sa.Integer(), nullable=False),
        sa.Column('entry_date', sa.Date(), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('entry_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_shipments_status'),
        sa.CheckConstraint('value >= 0', name='ck_shipments_value'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['tenant_id', 'so_id'], ['sales_orders.tenant_id', 'sales_orders.id'],
                                name='fk_shipments_so_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'warehouse_id'], ['warehouses.tenant_id', 'warehouses.id'],
                                name='fk_shipments_warehouse_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'],
                                name='fk_shipments_entry_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'],
                                name='fk_shipments_created_by'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'id', name='uq_shipments_tenant_id'),
        sa.UniqueConstraint('tenant_id', 'number'),
        sa.UniqueConstraint('entry_id', name='uq_shipments_entry_id'),
    )
    op.create_index('ix_shipments_so', 'shipments', ['tenant_id', 'so_id'])
    op.create_table(
        'shipment_lines',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('shipment_id', sa.Integer(), nullable=False),
        sa.Column('so_line_id', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.Integer(), nullable=False),
        sa.Column('qty', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('value', sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column('ledger_id', sa.Integer(), nullable=False),
        sa.CheckConstraint('qty > 0', name='ck_shipment_lines_qty'),
        sa.CheckConstraint('value >= 0', name='ck_shipment_lines_value'),
        sa.ForeignKeyConstraint(['tenant_id', 'shipment_id'], ['shipments.tenant_id', 'shipments.id'],
                                name='fk_shipment_lines_shipment_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'so_line_id'], ['so_lines.tenant_id', 'so_lines.id'],
                                name='fk_shipment_lines_so_line_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'item_id'], ['items.tenant_id', 'items.id'],
                                name='fk_shipment_lines_item_id'),
        sa.ForeignKeyConstraint(['tenant_id', 'ledger_id'], ['stock_ledger.tenant_id', 'stock_ledger.id'],
                                name='fk_shipment_lines_ledger_id'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('shipment_id', 'so_line_id'),
        sa.UniqueConstraint('ledger_id', name='uq_shipment_lines_ledger_id'),
    )
    op.create_index('ix_shipment_lines_so_line', 'shipment_lines', ['tenant_id', 'so_line_id'])

    counters: dict[tuple[int, str], int] = defaultdict(int)
    for s in sorted(plan, key=lambda s: (s["tenant_id"], s["run"][0].entry_date, s["run"][0].id)):
        first = s["run"][0]
        series = (s["tenant_id"], f"SH-{fy_label(first.entry_date)}")
        counters[series] += 1
        value = -sum((m.value_delta for m in s["run"]), Decimal("0"))
        shipment_id = c.execute(sa.text("""
            INSERT INTO shipments(tenant_id, number, so_id, warehouse_id, entry_date, value, entry_id, status,
                                  created_by, created_at)
            VALUES (:t, :n, :so, :wh, :d, :v, :e, :st, :u, :at) RETURNING id"""), {
            "t": s["tenant_id"], "n": f"{series[1]}-{counters[series]:05d}", "so": s["so_id"],
            "wh": first.warehouse_id, "d": first.entry_date, "v": value, "e": s["entry"].id,
            "st": "reversed" if first.reversed else "posted", "u": first.user_id, "at": first.created_at}).scalar()
        for m, ln in s["lines"]:
            c.execute(sa.text("""
                INSERT INTO shipment_lines(tenant_id, shipment_id, so_line_id, item_id, qty, value, ledger_id)
                VALUES (:t, :s, :l, :i, :q, :v, :m)"""), {"t": s["tenant_id"], "s": shipment_id, "l": ln.id,
                                                        "i": m.item_id, "q": -m.qty_delta, "v": -m.value_delta, "m": m.id})
    for (tenant_id, prefix), last in counters.items():
        c.execute(sa.text("INSERT INTO doc_counters(tenant_id, prefix, last) VALUES (:t, :p, :n)"),
                  {"t": tenant_id, "p": prefix, "n": last})
    c.execute(sa.text("UPDATE so_lines l SET shipped_qty = l.qty FROM sales_orders so "
                      "WHERE so.tenant_id = l.tenant_id AND so.id = l.so_id AND so.status IN ('shipped', 'invoiced', 'paid')"))


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text("""
        SELECT so.tenant_id, so.number FROM sales_orders so
        WHERE (SELECT count(*) FROM shipments s WHERE s.tenant_id = so.tenant_id AND s.so_id = so.id
               AND s.status = 'posted') > 1
           OR EXISTS (SELECT 1 FROM so_lines l WHERE l.tenant_id = so.tenant_id AND l.so_id = so.id
                      AND l.shipped_qty > 0 AND l.shipped_qty < l.qty)
        ORDER BY so.tenant_id, so.id""")).all()
    if found:
        raise RuntimeError("sales orders shipped in parts: " + ", ".join(f"{n} of company {t}" for t, n in found) +
                           ". Nothing was changed: this revision's schema ships an order whole.")
    c.execute(sa.text("DELETE FROM doc_counters WHERE prefix LIKE 'SH-%'"))
    op.drop_index('ix_shipment_lines_so_line', table_name='shipment_lines')
    op.drop_table('shipment_lines')
    op.drop_index('ix_shipments_so', table_name='shipments')
    op.drop_table('shipments')
    op.drop_constraint('uq_so_lines_tenant_id', 'so_lines', type_='unique')
    op.drop_constraint('ck_so_lines_shipped', 'so_lines', type_='check')
    op.drop_column('so_lines', 'shipped_qty')
    op.alter_column('doc_counters', 'prefix', type_=sa.String(length=10), existing_type=sa.String(length=20),
                    existing_nullable=False)
