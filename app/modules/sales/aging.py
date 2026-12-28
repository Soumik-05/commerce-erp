"""AR aging (roadmap 1.8): what customers owe as of any date, by customer and by invoice, in buckets of days past the
invoice's due date (the one frozen on it at invoicing: invoice date + the customer's terms then).

Computed from dated append-only rows only, no snapshot: an invoice dated on or before as_of owes its total less its
allocations (signed: an unallocation, a receipt reversal or a credit note's take-back is negative) and its credit
notes dated on or before as_of. A customer's advance as of that day is what their receipts dated by then kept: amount
less allocations and refunds dated by then, nothing once the receipt was reversed by then. Postings are never dated
before a document's last posting nor in a closed period, so asking for a past day gives what the report said that
day. The bucket totals equal 1100 Receivables as of as_of and the advances 2300 (matches).

Short payments, TDS and marketplace commissions age as open until write-offs exist (R28)."""
import csv
import io
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from app.modules.finance import service as finance
from app.modules.partners import service as partners

from .models import CreditNote, CustomerReceipt, CustomerRefund, Invoice, ReceiptAllocation, SalesOrder

CENT, ZERO = Decimal("0.01"), Decimal("0.00")
BUCKETS = ("not_due", "0_30", "31_60", "61_90", "over_90")


def bucket(days_past_due: int) -> str:
    """not_due before the due date; 0_30 from the due date itself up to 30 days late; then 31_60, 61_90, over_90."""
    if days_past_due < 0:
        return "not_due"
    return "0_30" if days_past_due <= 30 else "31_60" if days_past_due <= 60 else "61_90" if days_past_due <= 90 \
        else "over_90"


def _sums(db: Session, model, key: str, amount: str, day: str, tenant_id: int, as_of: date) -> dict[int, Decimal]:
    """{key: the sum of amount over the model's rows of the company dated (day) on or before as_of}: one grouped query."""
    k = getattr(model, key)
    q = (select(k, func.sum(getattr(model, amount))).where(model.tenant_id == tenant_id, getattr(model, day) <= as_of)
         .group_by(k))
    return {i: Decimal(str(v)) for i, v in db.execute(q)}


def aging(db: Session, tenant_id: int, as_of: date | None = None, customer_id: int | None = None) -> dict:
    """The aging as of as_of (the company's today by default; 422 a date after it): customers sorted by name, each with
    their bucket sums, total, advances and net (total less advances), and their open invoices oldest due date first;
    the totals; 1100 and 2300 as of as_of and whether the report equals them (only when not filtered by customer).
    customer_id: one customer of the company (404 otherwise)."""
    today = finance.today(db, tenant_id)
    as_of = as_of or today
    if as_of > today:
        raise DomainError(422, "as_of cannot be in the future", {"today": today.isoformat()})
    customers = {p.id: p for p in partners.list_partners(db, tenant_id, "customer")}
    if customer_id is not None and customer_id not in customers:
        raise DomainError(404, "Customer not found")
    invq = (select(Invoice, SalesOrder.number)
            .join(SalesOrder, (SalesOrder.tenant_id == Invoice.tenant_id) & (SalesOrder.id == Invoice.so_id))
            .where(Invoice.tenant_id == tenant_id, Invoice.invoice_date <= as_of))
    rq = select(CustomerReceipt).where(CustomerReceipt.tenant_id == tenant_id, CustomerReceipt.receipt_date <= as_of)
    if customer_id is not None:
        invq = invq.where(Invoice.customer_id == customer_id)
        rq = rq.where(CustomerReceipt.customer_id == customer_id)
    invoices = db.execute(invq).all()
    allocated = _sums(db, ReceiptAllocation, "invoice_id", "amount", "allocation_date", tenant_id, as_of)
    credited = _sums(db, CreditNote, "invoice_id", "total", "note_date", tenant_id, as_of)
    receipts = db.scalars(rq).all()
    by_receipt = _sums(db, ReceiptAllocation, "receipt_id", "amount", "allocation_date", tenant_id, as_of)
    refunded = _sums(db, CustomerRefund, "receipt_id", "amount", "refund_date", tenant_id, as_of)
    reversed_on = finance.reversal_dates(db, tenant_id, [r.entry_id for r in receipts if r.status == "reversed"])

    rows: dict[int, dict] = {}

    def row(cid: int) -> dict:
        if cid not in rows:
            rows[cid] = {"customer_id": cid, "customer": customers[cid].name if cid in customers else None,
                         **{b: ZERO for b in BUCKETS}, "total": ZERO, "advances": ZERO, "invoices": []}
        return rows[cid]

    for inv, so_number in invoices:
        paid, cred = allocated.get(inv.id, ZERO), credited.get(inv.id, ZERO)
        left = (inv.total - paid - cred).quantize(CENT)
        if left == 0:
            continue
        days = (as_of - inv.due_date).days
        b, r = bucket(days), row(inv.customer_id)
        r[b] += left
        r["total"] += left
        r["invoices"].append({"invoice_id": inv.id, "number": inv.number, "so_id": inv.so_id, "so_number": so_number,
                              "invoice_date": inv.invoice_date, "due_date": inv.due_date, "days_past_due": days,
                              "bucket": b, "total": inv.total, "paid": paid.quantize(CENT),
                              "credited": cred.quantize(CENT), "open": left})
    for rc in receipts:
        gone = reversed_on.get(rc.entry_id)
        if gone is not None and gone <= as_of:
            continue
        kept = (rc.amount - by_receipt.get(rc.id, ZERO) - refunded.get(rc.id, ZERO)).quantize(CENT)
        if kept:
            row(rc.customer_id)["advances"] += kept
    out = sorted(rows.values(), key=lambda r: (r["customer"] or "", r["customer_id"]))
    for r in out:
        r["net"] = r["total"] - r["advances"]
        r["invoices"].sort(key=lambda i: (i["due_date"], i["number"]))
    totals = {k: sum((r[k] for r in out), ZERO) for k in (*BUCKETS, "total", "advances", "net")}
    answer = {"as_of": as_of, "buckets": list(BUCKETS), "customer_id": customer_id, "customers": out, "totals": totals}
    if customer_id is None:
        ar = finance.account_balance(db, tenant_id, "1100", as_of)
        adv = -finance.account_balance(db, tenant_id, "2300", as_of) + 0
        answer.update(account_balance=ar, advances_balance=adv,
                      matches=totals["total"] == ar and totals["advances"] == adv)
    return answer


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
CSV_COLUMNS = ("kind", "customer", "invoice", "order", "invoice_date", "due_date", "days_past_due", "bucket", *BUCKETS,
               "open", "advances")


def text_cell(value) -> str:
    """A text cell of a CSV a person opens in a spreadsheet: one that starts with =, +, -, @, a tab or a carriage return
    gets a leading apostrophe, so a customer named "=HYPERLINK(...)" is shown as text and never run as a formula (CSV
    formula injection). Money and day counts are not text cells: they stay plain numbers."""
    s = "" if value is None else str(value)
    return "'" + s if s.startswith(FORMULA_START) else s


def aging_csv(report: dict) -> str:
    """The aging as CSV (UTF-8 with a byte order mark, so spreadsheets read names in any script): one row per open
    invoice (its amount in its bucket's column), one per customer with an advance, and the totals; money as plain
    decimals."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    blank = {b: "" for b in BUCKETS}
    for c in report["customers"]:
        for i in c["invoices"]:
            w.writerow(["invoice", text_cell(c["customer"]), text_cell(i["number"]), text_cell(i["so_number"]),
                        i["invoice_date"].isoformat(), i["due_date"].isoformat(), i["days_past_due"], i["bucket"],
                        *{**blank, i["bucket"]: i["open"]}.values(), i["open"], ""])
        if c["advances"]:
            w.writerow(["advance", text_cell(c["customer"]), "", "", "", "", "", "", *blank.values(), "", c["advances"]])
    t = report["totals"]
    w.writerow(["total", "", "", "", "", "", "", "", *(t[b] for b in BUCKETS), t["total"], t["advances"]])
    return "\ufeff" + buf.getvalue()
