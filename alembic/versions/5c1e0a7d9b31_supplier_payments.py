"""supplier payments

Roadmap 1.10: money paid to suppliers as payment documents, applied to their payable documents. supplier_payments
(numbered PV-26-27-000001 per company and financial year; only status and unallocated change, a trigger refuses any
other change, and a deferred trigger a payment committed without its journal entry), bill_balances (one per posted or
reversed bill, and one per PO with receipts from before bills: what is paid and debited on it, never more than its
total: a CHECK; a bill's total kept its value, 0 once reversed, by a trigger), supplier_payment_allocations (append-only:
an allocation, or the undoing of one, once and exactly, of the same payment and document, the document the payment's
supplier's and posted on or before it: a trigger). Journal entries get the ref type VENDOR_PAYMENT.

Existing data, replayed per PO in date order (date, entry id) from the journal: bills posted and reversed, receipts
from before bills (their AP credits) and their reversals, supplier payments (SUPPLIER_PAYMENT entries, ref the PO) and
their reversals, debit notes (roadmap 1.9). A payment becomes a payment document of the PO's supplier posted by its
entry (kept: journals never change), method other, numbered per company and year in (date, entry) order, the counters
set, applied to its PO's open documents oldest due first (due date, date; only those posted on or before it). A reversed
payment becomes a reversed document whose allocations were undone on the reversal's date. A bill reversed (or a
receipt from before bills reversed) while payments sat on it under the replay passes them on to the PO's other open
documents that day (an unallocation and an allocation, no entry: the books held them on the PO). A debit note takes its
share off each bill, what the bill no longer had open first taken back from its payments (newest first) to their
advance. Then each PO's paid is what is allocated to its documents (its paid less what debit notes took back), and its
debited its debit notes' totals.

Refused, listed, with nothing changed: a company with an account 1500 of another type; a payment entry that is not
exactly Dr 2000 / Cr 1000 of one positive amount, or whose PO is missing; a payment, or what a reversal passes on, that
the PO's documents posted on or before it cannot hold; a debit note whose recorded split (ap_amount, advance_amount)
differs from this replay, or a payment reversed after a debit note took part of it back (1.9 data only: 1.9 split at the
PO); a PO whose figures differ from the replay's. The downgrade refuses while any VENDOR_PAYMENT entry exists.

Revision ID: 5c1e0a7d9b31
Revises: 199b0b9eb2a5
Create Date: 2026-12-29 00:30:00.000000

"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5c1e0a7d9b31'
down_revision: Union[str, Sequence[str], None] = '199b0b9eb2a5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ZERO = Decimal("0.00")
JOURNAL_REF_TYPES = ("OPENING", "PO_RECEIPT", "SUPPLIER_BILL", "SUPPLIER_PAYMENT", "SO_SHIP", "INVOICE", "PAYMENT",
                     "RECEIPT", "SO_RETURN", "CREDIT_NOTE", "REFUND", "VENDOR_RETURN", "DEBIT_NOTE")


def _ref_check(types) -> str:
    return "ref_type IN (" + ", ".join(f"'{t}'" for t in types) + ")"


def _fy_short(d) -> str:       # copied (app.core.numbering.fy_short) so this migration never changes
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


FORBID = """CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION erp_forbid_change();
CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change();"""
ALLOCATION_FN = """CREATE FUNCTION erp_supplier_allocation_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p record; b record; o record;
BEGIN
    SELECT vendor_id, payment_date INTO p FROM supplier_payments WHERE tenant_id = NEW.tenant_id AND id = NEW.payment_id;
    SELECT vendor_id, doc_date INTO b FROM bill_balances WHERE tenant_id = NEW.tenant_id AND id = NEW.balance_id;
    IF p.vendor_id IS DISTINCT FROM b.vendor_id OR NEW.allocation_date < b.doc_date
       OR NEW.allocation_date < p.payment_date THEN
        RAISE EXCEPTION 'allocation % must apply a payment to its own supplier''s document, dated on or after both', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reverses_id IS NOT NULL THEN
        SELECT payment_id, balance_id, amount, kind, allocation_date INTO o FROM supplier_payment_allocations
         WHERE tenant_id = NEW.tenant_id AND id = NEW.reverses_id;
        IF o.kind IS DISTINCT FROM 'allocation' OR o.payment_id <> NEW.payment_id OR o.balance_id <> NEW.balance_id
           OR o.amount <> -NEW.amount OR NEW.allocation_date < o.allocation_date THEN
            RAISE EXCEPTION 'allocation % must undo allocation % exactly: same payment and document, the opposite '
                'amount, not dated before it', NEW.id, NEW.reverses_id USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END $$"""
PAYMENT_CHANGE_FN = """CREATE FUNCTION erp_supplier_payment_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (OLD.entry_id IS NOT NULL AND NEW.entry_id IS DISTINCT FROM OLD.entry_id)
       OR (NEW.tenant_id, NEW.number, NEW.vendor_id, NEW.payment_date, NEW.amount, NEW.method, NEW.reference,
           NEW.created_by, NEW.created_at) IS DISTINCT FROM (OLD.tenant_id, OLD.number, OLD.vendor_id, OLD.payment_date,
           OLD.amount, OLD.method, OLD.reference, OLD.created_by, OLD.created_at)
       OR (OLD.status = 'reversed' AND (NEW.status, NEW.unallocated) IS DISTINCT FROM (OLD.status, OLD.unallocated)) THEN
        RAISE EXCEPTION 'supplier payment %: only its status (posted to reversed) and unallocated amount change', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""
PAYMENT_POSTED_FN = """CREATE FUNCTION erp_supplier_payment_posted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM supplier_payments WHERE id = NEW.id AND entry_id IS NULL) THEN
        RAISE EXCEPTION 'supplier payment % has no journal entry', NEW.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$"""
BALANCE_TOTAL_FN = """CREATE FUNCTION erp_bill_balance_total() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.kind = 'bill' AND NEW.total IS DISTINCT FROM (
        SELECT CASE WHEN status = 'posted' THEN value ELSE 0 END FROM supplier_bills
         WHERE tenant_id = NEW.tenant_id AND id = NEW.bill_id) THEN
        RAISE EXCEPTION 'balance of bill % must have its bill''s value while posted, 0 once reversed', NEW.bill_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.tenant_id, NEW.kind, NEW.bill_id, NEW.po_id, NEW.vendor_id, NEW.doc_date, NEW.due_date)
       IS DISTINCT FROM (OLD.tenant_id, OLD.kind, OLD.bill_id, OLD.po_id, OLD.vendor_id, OLD.doc_date, OLD.due_date) THEN
        RAISE EXCEPTION 'bill balance %: only its total, allocated and debited amounts change', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$"""


def MONEY(name: str):          # typed, so SQLite (tests) binds Decimal amounts too
    return sa.bindparam(name, type_=sa.Numeric(18, 2))


def before_bills_balances(c) -> None:
    """Every PO's receipts from before bills as one payable document (kind received_before_bills): what the PO counts
    as billed beyond its posted bills, dated by its first receipt and due that plus the supplier's payment terms; made or
    brought up to date. Also used by tests that post receipts the old way (tests/procurement/test_supplier_bills.py)."""
    rows = c.execute(sa.text(
        "SELECT po.tenant_id, po.id, po.vendor_id, po.billed - COALESCE((SELECT sum(b.value) FROM supplier_bills b "
        " WHERE b.tenant_id = po.tenant_id AND b.po_id = po.id AND b.status = 'posted'), 0) AS early, "
        "(SELECT min(je.entry_date) FROM journal_entries je WHERE je.tenant_id = po.tenant_id "
        " AND je.ref_type = 'PO_RECEIPT' AND je.ref_id = po.id) AS first_day, "
        "(SELECT pa.payment_terms_days FROM partners pa WHERE pa.tenant_id = po.tenant_id AND pa.id = po.vendor_id) AS terms "
        "FROM purchase_orders po ORDER BY po.tenant_id, po.id")).mappings().all()
    for r in rows:
        early = Decimal(str(r["early"])).quantize(Decimal("0.01"))      # SQLite (tests) gives floats and text dates
        first = date.fromisoformat(r["first_day"]) if isinstance(r["first_day"], str) else r["first_day"]
        known = c.execute(sa.text("SELECT id FROM bill_balances WHERE tenant_id = :t AND po_id = :p "
                                  "AND kind = 'received_before_bills'"), {"t": r["tenant_id"], "p": r["id"]}).scalar()
        if known is not None:
            c.execute(sa.text("UPDATE bill_balances SET total = :total WHERE id = :i").bindparams(MONEY("total")),
                      {"total": early, "i": known})
        elif early > 0 and first is not None:
            c.execute(sa.text(
                "INSERT INTO bill_balances (tenant_id, kind, bill_id, po_id, vendor_id, doc_date, due_date, total, "
                "allocated, debited) VALUES (:t, 'received_before_bills', NULL, :p, :v, :d, :due, :total, 0, 0)")
                .bindparams(MONEY("total"), sa.bindparam("d", type_=sa.Date), sa.bindparam("due", type_=sa.Date)),
                {"t": r["tenant_id"], "p": r["id"], "v": r["vendor_id"], "d": first,
                 "due": first + timedelta(days=r["terms"] if r["terms"] is not None else 30), "total": early})


def _amounts(c, ref_type: str, debit_code: str, credit_code: str) -> list:
    """The entries of one ref type that are not reversals, with what they debit to one account and credit to another,
    their line count, and their reversal (if any)."""
    return c.execute(sa.text(
        "SELECT je.id, je.tenant_id, je.ref_id AS po_id, je.entry_date, je.user_id, je.created_at, "
        "rv.id AS rev_id, rv.entry_date AS rev_date, rv.user_id AS rev_user, rv.created_at AS rev_at, "
        "(SELECT COALESCE(sum(l.debit), 0) FROM journal_lines l JOIN accounts a ON a.tenant_id = l.tenant_id "
        " AND a.id = l.account_id WHERE l.entry_id = je.id AND a.code = :dr) AS dr, "
        "(SELECT COALESCE(sum(l.credit), 0) FROM journal_lines l JOIN accounts a ON a.tenant_id = l.tenant_id "
        " AND a.id = l.account_id WHERE l.entry_id = je.id AND a.code = :cr) AS cr, "
        "(SELECT count(*) FROM journal_lines l WHERE l.entry_id = je.id) AS n_lines "
        "FROM journal_entries je LEFT JOIN journal_entries rv ON rv.reverses_id = je.id "
        "WHERE je.ref_type = :ref AND je.reverses_id IS NULL ORDER BY je.tenant_id, je.entry_date, je.id"),
        {"ref": ref_type, "dr": debit_code, "cr": credit_code}).mappings().all()


class _Doc:
    def __init__(self, key, tenant, po_id, vendor_id, bill_id, doc_date, due_date, total, rank):
        self.key, self.tenant, self.po_id, self.vendor_id, self.bill_id = key, tenant, po_id, vendor_id, bill_id
        self.doc_date, self.due_date, self.total, self.rank = doc_date, due_date, Decimal(total), rank
        self.allocated = self.debited = ZERO

    def open(self):
        return self.total - self.allocated - self.debited


def _plan(c) -> tuple[list[str], dict]:
    """(problems, what to write): the replay described above."""
    problems = []
    pos = {(r.tenant_id, r.id): r for r in c.execute(sa.text(
        "SELECT po.tenant_id, po.id, po.number, po.vendor_id, po.billed, po.paid, po.debited, po.advanced, "
        "pa.payment_terms_days AS terms FROM purchase_orders po LEFT JOIN partners pa ON pa.tenant_id = po.tenant_id "
        "AND pa.id = po.vendor_id"))}
    events = defaultdict(list)                       # (tenant, po) -> [(date, entry id, kind, data)]
    docs: dict = {}
    for b in c.execute(sa.text(
            "SELECT b.tenant_id, b.id, b.po_id, b.vendor_id, b.number, b.value, b.status, b.entry_id, b.entry_date, "
            "b.due_date, rv.id AS rev_id, rv.entry_date AS rev_date FROM supplier_bills b LEFT JOIN journal_entries rv "
            "ON rv.reverses_id = b.entry_id WHERE b.status IN ('posted', 'reversed') ORDER BY b.tenant_id, b.id")).mappings():
        doc = _Doc(("bill", b["id"]), b["tenant_id"], b["po_id"], b["vendor_id"], b["id"], b["entry_date"], b["due_date"],
                   b["value"], (1, b["id"]))
        docs[doc.key] = doc
        events[(b["tenant_id"], b["po_id"])].append((b["entry_date"], b["entry_id"], "bill", doc))
        if b["status"] == "reversed":
            events[(b["tenant_id"], b["po_id"])].append((b["rev_date"], b["rev_id"], "bill_reversal", doc))
    early: dict = {}
    for r in _amounts(c, "PO_RECEIPT", "1200", "2000"):     # receipts from before bills credited 2000
        if r["cr"] <= 0:
            continue
        key = (r["tenant_id"], r["po_id"])
        po = pos.get(key)
        if po is None:
            continue
        if key not in early:
            terms = po.terms if po.terms is not None else 30
            early[key] = _Doc(("early", key), r["tenant_id"], r["po_id"], po.vendor_id, None, r["entry_date"],
                              r["entry_date"] + timedelta(days=terms), ZERO, (0, r["po_id"]))
            docs[early[key].key] = early[key]
        events[key].append((r["entry_date"], r["id"], "early", (early[key], Decimal(r["cr"]))))
        if r["rev_id"] is not None:
            events[key].append((r["rev_date"], r["rev_id"], "early_reversal", (early[key], Decimal(r["cr"]))))
    pays = []
    for p in _amounts(c, "SUPPLIER_PAYMENT", "2000", "1000"):
        po = pos.get((p["tenant_id"], p["po_id"]))
        name = f"supplier payment entry {p['id']} of company {p['tenant_id']}"
        if po is None:
            problems.append(f"{name}: its purchase order {p['po_id']} is missing")
            continue
        if p["n_lines"] != 2 or p["dr"] != p["cr"] or p["cr"] <= 0:
            problems.append(f"{name} ({po.number}) is not Dr 2000 / Cr 1000 of one positive amount")
            continue
        pay = {**p, "amount": Decimal(p["dr"]), "vendor_id": po.vendor_id, "rows": [], "unallocated": ZERO}
        pays.append(pay)
        events[(p["tenant_id"], p["po_id"])].append((p["entry_date"], p["id"], "pay", pay))
        if p["rev_id"] is not None:
            events[(p["tenant_id"], p["po_id"])].append((p["rev_date"], p["rev_id"], "pay_reversal", pay))
    shares = defaultdict(lambda: defaultdict(lambda: ZERO))
    for ln in c.execute(sa.text("SELECT note_id, bill_id, value + cgst + sgst + igst AS amount "
                                "FROM supplier_debit_note_lines ORDER BY id")).mappings():
        shares[ln["note_id"]][ln["bill_id"]] += Decimal(ln["amount"])
    notes = c.execute(sa.text("SELECT id, tenant_id, po_id, number, note_date, entry_id, total, ap_amount, advance_amount "
                              "FROM supplier_debit_notes ORDER BY tenant_id, id")).mappings().all()
    for n in notes:
        events[(n["tenant_id"], n["po_id"])].append((n["note_date"], n["entry_id"], "note", n))

    rows = []           # allocation rows in order: dict(pay, doc, amount, kind, date, undoes (row index), entry_id, by, at)
    standing = defaultdict(list)                     # doc key -> [row index] still standing, oldest first

    def allocate(pay, amount, day, po_key, kind="allocation", entry_id=None, by=None, at=None, only=None):
        left = amount
        targets = [only] if only else sorted((d for d in docs.values() if (d.tenant, d.po_id) == po_key),
                                             key=lambda d: (d.due_date, d.doc_date, d.rank))
        for d in targets:
            take = min(d.open(), left)
            if d.doc_date > day or take <= 0:
                continue
            rows.append({"pay": pay, "doc": d, "amount": take, "kind": kind, "date": day, "undoes": None,
                         "entry_id": entry_id, "by": by, "at": at})
            standing[d.key].append(len(rows) - 1)
            pay["rows"].append(len(rows) - 1)
            d.allocated += take
            left -= take
            if left == 0:
                break
        return left

    def undo(i, kind, day, entry_id=None, by=None, at=None):
        r = rows[i]
        rows.append({"pay": r["pay"], "doc": r["doc"], "amount": -r["amount"], "kind": kind, "date": day, "undoes": i,
                     "entry_id": entry_id, "by": by, "at": at})
        standing[r["doc"].key].remove(i)
        r["doc"].allocated -= r["amount"]
        return r

    def pass_on(d, excess, day, po_key, name):
        """Moves excess of what payments hold on d (newest first) to the PO's other open documents that day."""
        for i in sorted(standing[d.key], key=lambda i: (rows[i]["date"], i), reverse=True):
            if excess <= 0:
                break
            r = undo(i, "unallocation", day)
            moved = min(r["amount"], excess)
            if moved < r["amount"]:
                allocate(r["pay"], r["amount"] - moved, day, po_key, only=d)
            excess -= moved
            if allocate(r["pay"], moved, day, po_key):
                problems.append(f"{name}: the PO's other documents posted on or before {day} cannot hold what its "
                                f"payments held on it")

    for po_key in sorted(events):
        po = pos.get(po_key)
        if po is None:
            continue
        for day, entry_id, kind, data in sorted(events[po_key], key=lambda e: (e[0], e[1])):
            if kind == "bill":
                continue                                    # posted from the start; only its date limits payments
            if kind == "early":
                data[0].total += data[1]
            elif kind == "pay":
                if allocate(data, data["amount"], day, po_key, by=data["user_id"], at=data["created_at"]):
                    problems.append(f"supplier payment entry {data['id']} of {po.number} of company {po_key[0]}: its "
                                    f"PO's documents posted on or before {day} cannot hold it")
            elif kind == "pay_reversal":
                if data["unallocated"]:
                    problems.append(f"supplier payment entry {data['id']} of {po.number} of company {po_key[0]} was "
                                    f"reversed after a debit note took {data['unallocated']} of it back")
                for i in [i for i in data["rows"] if i in standing[rows[i]["doc"].key]]:
                    undo(i, "payment_reversal", day, by=data["rev_user"], at=data["rev_at"])
            elif kind == "bill_reversal":
                data.total = ZERO                           # open < 0 until passed on: nothing allocates to it
                if data.allocated:
                    pass_on(data, data.allocated, day, po_key, f"bill {data.bill_id} of {po.number} (reversed {day})")
            elif kind == "early_reversal":
                d, value = data
                d.total -= value
                if d.allocated + d.debited > d.total:
                    pass_on(d, d.allocated + d.debited - d.total, day, po_key,
                            f"receipts from before bills of {po.number} (one reversed {day})")
            elif kind == "note":
                back_total = ZERO
                for bill_id, share in sorted(shares[data["id"]].items()):
                    d = docs[("bill", bill_id)]
                    back = max(share - d.open(), ZERO)
                    left = back
                    for i in sorted(standing[d.key], key=lambda i: (rows[i]["date"], i), reverse=True):
                        if left <= 0:
                            break
                        r = undo(i, "debit_note", day, entry_id=data["entry_id"])
                        take = min(r["amount"], left)
                        if take < r["amount"]:
                            allocate(r["pay"], r["amount"] - take, day, po_key, entry_id=data["entry_id"], only=d)
                        r["pay"]["unallocated"] += take
                        left -= take
                    if left:
                        problems.append(f"debit note {data['number']} of company {po_key[0]}: bill {bill_id}'s payments "
                                        f"do not hold {back}")
                    d.debited += share
                    back_total += back
                if back_total != data["advance_amount"] or data["total"] - back_total != data["ap_amount"]:
                    problems.append(f"debit note {data['number']} of company {po_key[0]} records {data['ap_amount']} off "
                                    f"what was owed and {data['advance_amount']} as an advance; per bill they are "
                                    f"{data['total'] - back_total} and {back_total}")
    paid = defaultdict(lambda: ZERO)
    for d in docs.values():
        paid[(d.tenant, d.po_id)] += d.allocated
    debited = defaultdict(lambda: ZERO)
    for n in notes:
        debited[(n["tenant_id"], n["po_id"])] += Decimal(n["total"])
    for key, po in pos.items():
        if paid[key] != po.paid - po.advanced:
            problems.append(f"{po.number} of company {key[0]}: paid {po.paid} less {po.advanced} taken back by debit "
                            f"notes, its payments' allocations {paid[key]}")
        early_total = early[key].total if key in early else ZERO
        bills = sum((d.total for d in docs.values() if d.bill_id is not None and (d.tenant, d.po_id) == key), ZERO)
        if early_total + bills != po.billed:
            problems.append(f"{po.number} of company {key[0]}: billed {po.billed}, its documents {early_total + bills}")
    return problems, {"docs": docs, "rows": rows, "pays": pays, "paid": paid, "debited": debited}


def _backfill(c, plan: dict) -> None:
    ids = {}
    for d in sorted(plan["docs"].values(), key=lambda d: (d.tenant, d.rank[0], d.po_id, d.rank[1])):
        ids[d.key] = c.execute(sa.text(
            "INSERT INTO bill_balances (tenant_id, kind, bill_id, po_id, vendor_id, doc_date, due_date, total, allocated, "
            "debited) VALUES (:t, :k, :b, :p, :v, :d, :due, :total, 0, 0) RETURNING id"),
            {"t": d.tenant, "k": "bill" if d.bill_id else "received_before_bills", "b": d.bill_id, "p": d.po_id,
             "v": d.vendor_id, "d": d.doc_date, "due": d.due_date, "total": d.total}).scalar()
    counters: dict[tuple[int, str], int] = defaultdict(int)
    for p in sorted(plan["pays"], key=lambda p: (p["tenant_id"], p["entry_date"], p["id"])):
        series = (p["tenant_id"], f"PV-{_fy_short(p['entry_date'])}")
        counters[series] += 1
        p["doc_id"] = c.execute(sa.text(
            "INSERT INTO supplier_payments (tenant_id, number, vendor_id, payment_date, amount, unallocated, method, "
            "reference, status, entry_id, created_by, created_at) VALUES (:t, :n, :v, :d, :amount, :left, 'other', NULL, "
            ":status, :e, :by, :at) RETURNING id"),
            {"t": p["tenant_id"], "n": f"{series[1]}-{counters[series]:06d}", "v": p["vendor_id"], "d": p["entry_date"],
             "amount": p["amount"], "left": ZERO if p["rev_id"] else p["unallocated"],
             "status": "reversed" if p["rev_id"] else "posted", "e": p["id"], "by": p["user_id"],
             "at": p["created_at"]}).scalar()
    written = {}
    for i, r in enumerate(plan["rows"]):
        written[i] = c.execute(sa.text(
            "INSERT INTO supplier_payment_allocations (tenant_id, payment_id, balance_id, kind, amount, allocation_date, "
            "reverses_id, entry_id, created_by, created_at) VALUES (:t, :p, :b, :k, :a, :d, :rev, :e, :by, "
            "COALESCE(:at, now())) RETURNING id"),
            {"t": r["doc"].tenant, "p": r["pay"]["doc_id"], "b": ids[r["doc"].key], "k": r["kind"], "a": r["amount"],
             "d": r["date"], "rev": written[r["undoes"]] if r["undoes"] is not None else None, "e": r["entry_id"],
             "by": r["by"], "at": r["at"]}).scalar()
    for d in plan["docs"].values():
        if d.allocated or d.debited:
            c.execute(sa.text("UPDATE bill_balances SET allocated = :a, debited = :db WHERE id = :i"),
                      {"a": d.allocated, "db": d.debited, "i": ids[d.key]})
    for (tenant, po_id), amount in plan["paid"].items():
        c.execute(sa.text("UPDATE purchase_orders SET paid = :a WHERE tenant_id = :t AND id = :p"),
                  {"a": amount, "t": tenant, "p": po_id})
    for (tenant, po_id), amount in plan["debited"].items():
        c.execute(sa.text("UPDATE purchase_orders SET debited = :a WHERE tenant_id = :t AND id = :p"),
                  {"a": amount, "t": tenant, "p": po_id})
    for (tenant, prefix), last in counters.items():
        c.execute(sa.text("INSERT INTO doc_counters (tenant_id, prefix, last) VALUES (:t, :p, :n)"),
                  {"t": tenant, "p": prefix, "n": last})


def upgrade() -> None:
    c = op.get_bind()
    clash = c.execute(sa.text("SELECT tenant_id, type FROM accounts WHERE code = '1500' AND type <> 'asset' "
                              "ORDER BY tenant_id")).all()
    problems = [f"company {t} has an account 1500 of type {typ}" for t, typ in clash]
    found, plan = _plan(c)
    problems += found
    if problems:
        raise RuntimeError("supplier payments that cannot become payment documents: " + "; ".join(problems) +
                           ". Nothing was changed.")
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries",
                               _ref_check(JOURNAL_REF_TYPES + ("VENDOR_PAYMENT",)))
    op.create_table('supplier_payments',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.String(length=16), nullable=False),
    sa.Column('vendor_id', sa.Integer(), nullable=False),
    sa.Column('payment_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('unallocated', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('method', sa.String(length=10), nullable=False),
    sa.Column('reference', sa.String(length=50), nullable=True),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('entry_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("amount > 0 AND unallocated >= 0 AND unallocated <= amount AND (status = 'posted' OR unallocated = 0)", name='ck_supplier_payments_amounts'),
    sa.CheckConstraint("method IN ('cash', 'bank', 'upi', 'cheque', 'card', 'other')", name='ck_supplier_payments_method'),
    sa.CheckConstraint("status IN ('posted', 'reversed')", name='ck_supplier_payments_status'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_supplier_payments_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_supplier_payments_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['partners.tenant_id', 'partners.id'], name='fk_supplier_payments_vendor_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('entry_id', name='uq_supplier_payments_entry_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_supplier_payments_tenant_id'),
    sa.UniqueConstraint('tenant_id', 'number')
    )
    op.create_index('ix_supplier_payments_date', 'supplier_payments', ['tenant_id', 'payment_date'], unique=False)
    op.create_index('ix_supplier_payments_vendor', 'supplier_payments', ['tenant_id', 'vendor_id'], unique=False)
    op.create_table('bill_balances',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('bill_id', sa.Integer(), nullable=True),
    sa.Column('po_id', sa.Integer(), nullable=False),
    sa.Column('vendor_id', sa.Integer(), nullable=False),
    sa.Column('doc_date', sa.Date(), nullable=False),
    sa.Column('due_date', sa.Date(), nullable=False),
    sa.Column('total', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('allocated', sa.Numeric(precision=18, scale=2), server_default='0', nullable=False),
    sa.Column('debited', sa.Numeric(precision=18, scale=2), server_default='0', nullable=False),
    sa.CheckConstraint("(kind = 'bill') = (bill_id IS NOT NULL)", name='ck_bill_balances_bill'),
    sa.CheckConstraint("allocated >= 0 AND debited >= 0 AND allocated + debited <= total", name='ck_bill_balances_allocated'),
    sa.CheckConstraint("kind IN ('bill', 'received_before_bills')", name='ck_bill_balances_kind'),
    sa.ForeignKeyConstraint(['tenant_id', 'bill_id'], ['supplier_bills.tenant_id', 'supplier_bills.id'], name='fk_bill_balances_bill_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'po_id'], ['purchase_orders.tenant_id', 'purchase_orders.id'], name='fk_bill_balances_po_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'vendor_id'], ['partners.tenant_id', 'partners.id'], name='fk_bill_balances_vendor_id'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'bill_id', name='uq_bill_balances_bill'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_bill_balances_tenant_id')
    )
    op.create_index('ix_bill_balances_po', 'bill_balances', ['tenant_id', 'po_id'], unique=False)
    op.create_index('ix_bill_balances_vendor', 'bill_balances', ['tenant_id', 'vendor_id'], unique=False)
    op.create_index('ux_bill_balances_before_bills', 'bill_balances', ['tenant_id', 'po_id'], unique=True,
                    postgresql_where=sa.text("kind = 'received_before_bills'"))
    op.create_table('supplier_payment_allocations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), nullable=False),
    sa.Column('payment_id', sa.Integer(), nullable=False),
    sa.Column('balance_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('amount', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('allocation_date', sa.Date(), nullable=False),
    sa.Column('reverses_id', sa.Integer(), nullable=True),
    sa.Column('entry_id', sa.Integer(), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("amount <> 0 AND (kind = 'allocation') = (amount > 0) AND (kind = 'allocation') = (reverses_id IS NULL)", name='ck_supplier_payment_allocations_amount'),
    sa.CheckConstraint("kind IN ('allocation', 'unallocation', 'payment_reversal', 'debit_note')", name='ck_supplier_payment_allocations_kind'),
    sa.ForeignKeyConstraint(['tenant_id', 'balance_id'], ['bill_balances.tenant_id', 'bill_balances.id'], name='fk_supplier_payment_allocations_balance_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'created_by'], ['users.tenant_id', 'users.id'], name='fk_supplier_payment_allocations_created_by'),
    sa.ForeignKeyConstraint(['tenant_id', 'entry_id'], ['journal_entries.tenant_id', 'journal_entries.id'], name='fk_supplier_payment_allocations_entry_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'payment_id'], ['supplier_payments.tenant_id', 'supplier_payments.id'], name='fk_supplier_payment_allocations_payment_id'),
    sa.ForeignKeyConstraint(['tenant_id', 'reverses_id'], ['supplier_payment_allocations.tenant_id', 'supplier_payment_allocations.id'], name='fk_supplier_payment_allocations_reverses_id'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('reverses_id', name='uq_supplier_payment_allocations_reverses_id'),
    sa.UniqueConstraint('tenant_id', 'id', name='uq_supplier_payment_allocations_tenant_id')
    )
    op.create_index('ix_supplier_payment_allocations_balance', 'supplier_payment_allocations', ['tenant_id', 'balance_id'], unique=False)
    op.create_index('ix_supplier_payment_allocations_payment', 'supplier_payment_allocations', ['tenant_id', 'payment_id'], unique=False)
    for statement in FORBID.format(t="supplier_payment_allocations").split("\n"):
        op.execute(statement)
    op.execute(ALLOCATION_FN)
    op.execute("CREATE TRIGGER trg_supplier_payment_allocations_check BEFORE INSERT ON supplier_payment_allocations "
               "FOR EACH ROW EXECUTE FUNCTION erp_supplier_allocation_check()")
    op.execute(PAYMENT_CHANGE_FN)
    op.execute("CREATE TRIGGER trg_supplier_payments_change BEFORE UPDATE ON supplier_payments FOR EACH ROW "
               "EXECUTE FUNCTION erp_supplier_payment_change()")
    op.execute(PAYMENT_POSTED_FN)
    op.execute("CREATE CONSTRAINT TRIGGER trg_supplier_payments_posted AFTER INSERT OR UPDATE ON supplier_payments "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erp_supplier_payment_posted()")
    op.execute(BALANCE_TOTAL_FN)
    op.execute("CREATE TRIGGER trg_bill_balances_total BEFORE INSERT OR UPDATE ON bill_balances FOR EACH ROW "
               "EXECUTE FUNCTION erp_bill_balance_total()")
    _backfill(c, plan)


def downgrade() -> None:
    c = op.get_bind()
    found = c.execute(sa.text("SELECT tenant_id, count(*) FROM journal_entries WHERE ref_type = 'VENDOR_PAYMENT' "
                              "GROUP BY tenant_id ORDER BY tenant_id")).all()
    if found:
        raise RuntimeError("supplier payment entries posted since 1.10, which the earlier schema cannot read: " +
                           ", ".join(f"{n} of company {t}" for t, n in found) + ". Nothing was changed.")
    # 1.9's figures again: paid counted what debit notes took back, debited only what they took off what was owed
    c.execute(sa.text("UPDATE purchase_orders SET paid = paid + advanced, debited = COALESCE((SELECT sum(n.ap_amount) "
                      "FROM supplier_debit_notes n WHERE n.tenant_id = purchase_orders.tenant_id "
                      "AND n.po_id = purchase_orders.id), 0)"))
    op.drop_index('ix_supplier_payment_allocations_payment', table_name='supplier_payment_allocations')
    op.drop_index('ix_supplier_payment_allocations_balance', table_name='supplier_payment_allocations')
    op.drop_table('supplier_payment_allocations')        # their triggers go with them
    op.drop_index('ux_bill_balances_before_bills', table_name='bill_balances', postgresql_where=sa.text("kind = 'received_before_bills'"))
    op.drop_index('ix_bill_balances_vendor', table_name='bill_balances')
    op.drop_index('ix_bill_balances_po', table_name='bill_balances')
    op.drop_table('bill_balances')
    op.drop_index('ix_supplier_payments_vendor', table_name='supplier_payments')
    op.drop_index('ix_supplier_payments_date', table_name='supplier_payments')
    op.drop_table('supplier_payments')
    for fn in ("erp_bill_balance_total", "erp_supplier_payment_posted", "erp_supplier_payment_change",
               "erp_supplier_allocation_check"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_constraint("ck_journal_entries_ref_type", "journal_entries", type_="check")
    op.create_check_constraint("ck_journal_entries_ref_type", "journal_entries", _ref_check(JOURNAL_REF_TYPES))
    c.execute(sa.text("DELETE FROM doc_counters WHERE prefix LIKE 'PV-%'"))
