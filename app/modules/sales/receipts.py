"""Customer receipts (roadmap 1.6): money from a customer, applied to their invoices by allocations; what no invoice
holds is the customer's advance (2300 Customer Advances, a liability), allocated later or given back (a refund, 1.7:
Dr 2300 / Cr 1000). A credit note on a paid invoice (1.7) takes its allocations off, newest first, back to their
receipts' advances.

Books: a receipt posts Dr 1000 Cash its amount / Cr 1100 Receivables what it allocates / Cr 2300 the rest; allocating
an advance later posts Dr 2300 / Cr 1100, taking an allocation off again Dr 1100 / Cr 2300, all RECEIPT entries of the
receipt. So 1100 is always what the invoices leave open (their totals less their allocations and credit notes) and
2300 what the receipts leave unallocated. Each invoice's paid amount is its invoice_balances row (invoices never change); an order's
paid is what is allocated to its invoices, and its status follows (paid = invoiced with nothing due).

Locks, one order for every path: the customer's partner row (so two receipts of one customer never take the same
balance), then the orders of the invoices touched (by id), their balance rows (by invoice id), the receipt row, the
finance settings (posting_date), the number counter last."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import fy_short, next_number
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.partners import service as partners

from . import service as orders
from .models import CreditNote, CustomerReceipt, CustomerRefund, Invoice, InvoiceBalance, ReceiptAllocation, SalesOrder

CENT, ZERO = Decimal("0.01"), Decimal("0.00")
METHOD_OF_THE_ORDER_PAGE = "other"      # POST /sales-orders/{id}/payments names no method


def _customer(db: Session, ctx: Ctx, customer_id: int, lock: bool = False):
    p = partners.get_partner(db, customer_id)
    if p is None or p.tenant_id != ctx.tenant_id or p.kind != "customer":
        raise DomainError(404, "Customer not found")
    if lock:
        partners.lock_partner(db, ctx.tenant_id, customer_id)
    return p


def open_invoices(db: Session, tenant_id: int, customer_id: int, so_id: int | None = None) -> list[tuple[Invoice, Decimal]]:
    """The customer's invoices (of one order) that are not fully paid, oldest first (due date, then invoice date, then
    id), each with what is still open on it."""
    q = (select(Invoice, InvoiceBalance.total - InvoiceBalance.allocated - InvoiceBalance.credited)
         .join(InvoiceBalance, (InvoiceBalance.tenant_id == Invoice.tenant_id) & (InvoiceBalance.invoice_id == Invoice.id))
         .where(Invoice.tenant_id == tenant_id, Invoice.customer_id == customer_id,
                InvoiceBalance.allocated + InvoiceBalance.credited < InvoiceBalance.total))
    if so_id is not None:
        q = q.where(Invoice.so_id == so_id)
    return [(i, Decimal(str(o))) for i, o in db.execute(q.order_by(Invoice.due_date, Invoice.invoice_date, Invoice.id))]


def payment_status(total: Decimal, paid: Decimal, credited: Decimal = ZERO) -> str:
    """unpaid, partly_paid, paid (an invoice of 0 is paid; one whose credit notes give back what is not paid too), or
    credited: its credit notes give back all of it (roadmap 1.7)."""
    if total > 0 and credited >= total:
        return "credited"
    if paid + credited >= total:
        return "paid"
    return "partly_paid" if paid > 0 else "unpaid"


def balances(db: Session, tenant_id: int, invoice_ids) -> dict[int, InvoiceBalance]:
    """{invoice id: its balance row} (reading)."""
    ids = list(invoice_ids)
    if not ids:
        return {}
    return {b.invoice_id: b for b in db.scalars(select(InvoiceBalance).where(InvoiceBalance.tenant_id == tenant_id,
                                                                             InvoiceBalance.invoice_id.in_(ids)))}


def _lock(db: Session, ctx: Ctx, invoices: list[Invoice]) -> tuple[dict[int, SalesOrder], dict[int, InvoiceBalance]]:
    """Locks the orders of these invoices (by id) and then their balance rows (by invoice id), both read fresh."""
    sos = {i: orders.get_so(db, ctx, i) for i in sorted({inv.so_id for inv in invoices})}
    ids = sorted({inv.id for inv in invoices})
    found = {} if not ids else {b.invoice_id: b for b in db.scalars(
        select(InvoiceBalance).where(InvoiceBalance.tenant_id == ctx.tenant_id, InvoiceBalance.invoice_id.in_(ids))
        .order_by(InvoiceBalance.invoice_id).with_for_update().execution_options(populate_existing=True))}
    missing = [i for i in ids if i not in found]
    if missing:   # only data written by hand: every invoice gets its row when it is made (and by the 1.6 migration)
        raise RuntimeError(f"invoices {missing} of company {ctx.tenant_id} have no invoice_balances row")
    return sos, found


def _open(b: InvoiceBalance) -> Decimal:
    return b.total - b.allocated - b.credited


def _oldest_first(invoices: list[Invoice], bals: dict[int, InvoiceBalance], amount: Decimal,
                  day: date) -> list[tuple[Invoice, Decimal]]:
    """amount spread over the invoices (already oldest first) dated on or before day, each up to what it leaves open."""
    plan, left = [], amount
    for inv in invoices:
        take = min(_open(bals[inv.id]), left)
        if inv.invoice_date > day or take <= 0:
            continue
        plan.append((inv, take))
        left -= take
        if left == 0:
            break
    return plan


def _check(plan: list[tuple[Invoice, Decimal]], bals: dict[int, InvoiceBalance], day: date) -> None:
    for inv, amount in plan:
        if inv.invoice_date > day:
            raise DomainError(409, "This receipt is dated before an invoice it pays",
                              {"invoice_id": inv.id, "number": inv.number, "invoice_date": inv.invoice_date.isoformat()})
        if amount > _open(bals[inv.id]):
            raise DomainError(409, "Allocation exceeds the invoice's balance",
                              {"invoice_id": inv.id, "number": inv.number, "balance": str(_open(bals[inv.id]))})


def _apply(db: Session, ctx: Ctx, r: CustomerReceipt, inv: Invoice, amount: Decimal, day: date, kind: str,
           sos: dict[int, SalesOrder], bals: dict[int, InvoiceBalance], reverses_id: int | None = None,
           entry_id: int | None = None) -> None:
    """One allocation row (amount > 0) or the undoing of one (amount < 0), with the invoice's balance and its order's
    paid and status following."""
    r.allocations.append(ReceiptAllocation(tenant_id=ctx.tenant_id, receipt_id=r.id, invoice_id=inv.id, kind=kind,
                                           amount=amount, allocation_date=day, reverses_id=reverses_id,
                                           entry_id=entry_id, created_by=ctx.user_id))
    bals[inv.id].allocated += amount
    so = sos[inv.so_id]
    so.paid += amount
    orders._settle(so)


def receipt_ids_for_orders(db: Session, tenant_id: int, so_ids) -> list[int]:
    """The receipts applied to any invoice of these orders (also those since taken off again)."""
    ids = list(so_ids)
    if not ids:
        return []
    return list(db.scalars(select(ReceiptAllocation.receipt_id).distinct()
                           .join(Invoice, (Invoice.tenant_id == ReceiptAllocation.tenant_id)
                                 & (Invoice.id == ReceiptAllocation.invoice_id))
                           .where(ReceiptAllocation.tenant_id == tenant_id, Invoice.so_id.in_(ids))
                           .order_by(ReceiptAllocation.receipt_id)))


def _family(db: Session, tenant_id: int, so_ids, receipt_id: int | None = None) -> list[tuple[str, int]]:
    """The postings a receipt's posting keeps date order with (roadmap 1.6): those of every order whose invoices it
    pays (their shipments, invoices and the receipts applied to them) and its own."""
    refs = {ref for so_id in sorted(set(so_ids)) for ref in orders._postings(db, tenant_id, so_id)}
    if receipt_id is not None:
        refs |= {("RECEIPT", receipt_id), ("REFUND", receipt_id)}
    return sorted(refs)


def _invoices(db: Session, tenant_id: int, ids) -> dict[int, Invoice]:
    ids = list(ids)
    if not ids:
        return {}
    return {i.id: i for i in db.scalars(select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.id.in_(ids)))}


def _post(db: Session, ctx: Ctx, customer_id: int, amount: Decimal, method: str, reference: str | None, day: date,
          plan: list[tuple[Invoice, Decimal]], sos: dict[int, SalesOrder],
          bals: dict[int, InvoiceBalance]) -> CustomerReceipt:
    allocated = sum((a for _, a in plan), ZERO)
    number = next_number(db, ctx.tenant_id, "RC", fy_short(day), width=6)
    r = CustomerReceipt(tenant_id=ctx.tenant_id, number=number, customer_id=customer_id, receipt_date=day,
                        amount=amount, unallocated=amount - allocated, method=method, reference=reference,
                        status="posted", created_by=ctx.user_id)
    db.add(r)
    db.flush()
    entry = finance.post_journal(db, ctx.tenant_id, "RECEIPT", r.id, f"Receipt {number}",
                                 [("1000", amount, 0), ("1100", 0, allocated), ("2300", 0, amount - allocated)],
                                 entry_date=day, user_id=ctx.user_id)
    r.entry_id = entry.id
    for inv, a in plan:
        _apply(db, ctx, r, inv, a, day, "allocation", sos, bals)
    db.flush()
    audit(db, ctx, "customer_receipt", r.id, "create", {
        "number": number, "customer_id": customer_id, "amount": str(amount), "method": method, "reference": reference,
        "allocations": [{"invoice": inv.number, "amount": str(a)} for inv, a in plan],
        "advance": str(amount - allocated), "posting_date": day.isoformat()})
    return r


def create_receipt(db: Session, ctx: Ctx, customer_id: int, amount: Decimal, method: str, reference: str | None = None,
                   receipt_date: date | None = None, allocations: list[dict] | None = None) -> CustomerReceipt:
    """A receipt from the customer, dated receipt_date (default the company's today), applied to the invoices listed
    (each up to what it leaves open, in all up to the amount) or, without a list, to their open invoices oldest first;
    the rest is their advance ([] keeps it all as one). 404 another company's customer or invoice, or another
    customer's invoice; 409 an allocation over an invoice's balance or an invoice dated after the receipt; 422 an
    invoice listed twice or allocations over the amount."""
    _customer(db, ctx, customer_id, lock=True)
    if allocations is None:
        targets = [inv for inv, _ in open_invoices(db, ctx.tenant_id, customer_id)]
    else:
        ids = [a["invoice_id"] for a in allocations]
        if len(set(ids)) != len(ids):
            raise DomainError(422, "An invoice is listed twice")
        if sum((a["amount"] for a in allocations), ZERO) > amount:
            raise DomainError(422, "The allocations come to more than the receipt")
        found = {i: inv for i, inv in _invoices(db, ctx.tenant_id, ids).items() if inv.customer_id == customer_id}
        missing = [i for i in ids if i not in found]
        if missing:
            raise DomainError(404, "Invoice not found", {"invoice_ids": missing})
        targets = [found[i] for i in ids]
    sos, bals = _lock(db, ctx, targets)
    day = finance.posting_date(db, ctx.tenant_id, receipt_date)
    if allocations is None:
        plan = _oldest_first(targets, bals, amount, day)
    else:
        plan = [(found[a["invoice_id"]], a["amount"]) for a in allocations]
        _check(plan, bals, day)
    finance.posting_date(db, ctx.tenant_id, day, _family(db, ctx.tenant_id, [inv.so_id for inv, _ in plan]))
    return _post(db, ctx, customer_id, amount, method, reference, day, plan, sos, bals)


def pay_order(db: Session, ctx: Ctx, so_id: int, amount: Decimal, posting_date: date | None = None) -> SalesOrder:
    """POST /sales-orders/{id}/payments since 1.6: a receipt from the order's customer applied to the order's open
    invoices oldest first, up to what they leave due (as before: 409 "Only invoiced orders can be paid", "Payment must
    be positive and not exceed the amount due"; dated on or after the order's last posting). The order, locked."""
    so = orders.find_so(db, ctx.tenant_id, so_id)
    partners.lock_partner(db, ctx.tenant_id, so.customer_id)
    so = orders.get_so(db, ctx, so_id)
    if not orders.takes_payment(so):
        raise DomainError(409, "Only invoiced orders can be paid")
    targets = [inv for inv, _ in open_invoices(db, ctx.tenant_id, so.customer_id, so.id)]
    sos, bals = _lock(db, ctx, targets)
    sos[so.id] = so
    day = finance.posting_date(db, ctx.tenant_id, posting_date, orders._postings(db, ctx.tenant_id, so.id))
    due = so.invoiced - so.credited - so.paid
    if amount <= 0 or amount > due:
        raise DomainError(409, "Payment must be positive and not exceed the amount due", {"due": str(due)})
    plan = _oldest_first(targets, bals, amount, day)
    if sum((a for _, a in plan), ZERO) != amount:   # the order's invoices are dated on or before its last posting
        raise RuntimeError(f"sales order {so.id}: its open invoices do not hold the payment of {amount}")
    r = _post(db, ctx, so.customer_id, amount, METHOD_OF_THE_ORDER_PAGE, None, day, plan, sos, bals)
    audit(db, ctx, "sales_order", so.id, "payment", {"amount": str(amount), "posting_date": day.isoformat(),
                                                     "receipt": r.number})
    return so


def _find(db: Session, tenant_id: int, receipt_id: int, lock: bool = False) -> CustomerReceipt:
    """The receipt with its allocations and refunds, read fresh (FOR UPDATE with lock)."""
    q = select(CustomerReceipt).where(CustomerReceipt.tenant_id == tenant_id, CustomerReceipt.id == receipt_id)
    if lock:
        q = q.with_for_update()
    r = db.scalar(q.options(selectinload(CustomerReceipt.allocations), selectinload(CustomerReceipt.refunds))
                  .execution_options(populate_existing=True))
    if r is None:
        raise DomainError(404, "Receipt not found")
    return r


def standing(r: CustomerReceipt) -> list[ReceiptAllocation]:
    """The receipt's allocations that nothing has undone."""
    undone = {a.reverses_id for a in r.allocations if a.reverses_id is not None}
    return [a for a in r.allocations if a.kind == "allocation" and a.id not in undone]


def last_posting(r: CustomerReceipt) -> date:
    """The date of the receipt's last posting: itself, an allocation or the undoing of one (by a credit note too, whose
    entry is the order's), a refund."""
    return max([r.receipt_date, *(a.allocation_date for a in r.allocations), *(f.refund_date for f in r.refunds)])


def ensure_after(r: CustomerReceipt, day: date) -> None:
    last = last_posting(r)
    if day < last:
        raise DomainError(409, "This document already has a later posting", {"last_posting_date": last.isoformat()})


def _day(db: Session, ctx: Ctx, r: CustomerReceipt, requested: date | None, so_ids) -> date:
    """posting_date() for a later posting of the receipt: never before the last posting of the receipt itself (a
    payment from before 1.6 included) or of the orders whose invoices it touches."""
    day = finance.posting_date(db, ctx.tenant_id, requested, _family(db, ctx.tenant_id, so_ids, r.id))
    ensure_after(r, day)
    return day


def reverse_receipt(db: Session, ctx: Ctx, receipt_id: int, reason: str, posting_date: date | None = None,
                    only_order: int | None = None) -> tuple[CustomerReceipt, date]:
    """Undoes a whole receipt (a bounced cheque, one keyed against the wrong customer): each of its entries not yet
    reversed is (finance.reverse_entry), each allocation still standing is undone, so its invoices owe it again and its
    advance is gone. 409 "Already reversed"; segregation of duties (identity.ensure_may_reverse); never dated before the
    receipt's last posting. only_order (the order page's reversal): 409 unless the receipt pays only that order.
    A credit note that gave part of what the receipt paid back to its advance (take_back) moved it from 1100 to 2300 in
    the credit note's entry, which the receipt's own entries do not hold: reversing them alone would leave 1100 over
    what the invoices leave open and 2300 over the receipts' advances by that much (R30). A RECEIPT entry dated day
    moves it back (Dr 2300 / Cr 1100), so the receipt takes out of 2300 exactly the advance it kept."""
    r = _find(db, ctx.tenant_id, receipt_id)
    partners.lock_partner(db, ctx.tenant_id, r.customer_id)
    r = _find(db, ctx.tenant_id, receipt_id)
    live = standing(r)
    invs = _invoices(db, ctx.tenant_id, {a.invoice_id for a in live})
    sos, bals = _lock(db, ctx, list(invs.values()))
    r = _find(db, ctx.tenant_id, receipt_id, lock=True)
    if r.status == "reversed":
        raise DomainError(409, "Already reversed")
    if r.refunded:
        raise DomainError(409, "This receipt has refunds", {"refunded": str(r.refunded)})
    if only_order is not None and (r.unallocated or any(i.so_id != only_order for i in invs.values())):
        raise DomainError(409, "This receipt pays other invoices too: reverse it as a receipt",
                          {"receipt_id": r.id, "number": r.number})
    identity.ensure_may_reverse(ctx, {r.created_by})
    day = _day(db, ctx, r, posting_date, [i.so_id for i in invs.values()])
    entries = {r.entry_id} | {p["id"] for p in finance.postings(db, ctx.tenant_id, "RECEIPT", r.id) if not p["reversed"]}
    for entry_id in sorted(entries):
        finance.reverse_entry(db, ctx, entry_id, f"Reversal of receipt {r.number}", entry_date=day)
    given_back = _given_back(db, ctx.tenant_id, r)
    if given_back:
        finance.post_journal(db, ctx.tenant_id, "RECEIPT", r.id,
                             f"Reversal of receipt {r.number}: what credit notes gave back to its advance",
                             [("2300", given_back, 0), ("1100", 0, given_back)], entry_date=day, user_id=ctx.user_id)
    for a in live:
        _apply(db, ctx, r, invs[a.invoice_id], -a.amount, day, "receipt_reversal", sos, bals, reverses_id=a.id)
    r.status, r.unallocated = "reversed", ZERO
    db.flush()
    audit(db, ctx, "customer_receipt", r.id, "reverse", {"number": r.number, "reason": reason, "amount": str(r.amount),
          "allocations": [{"allocation_id": a.id, "amount": str(a.amount)} for a in live], "posting_date": day.isoformat()})
    return r, day


def order_receipts(db: Session, tenant_id: int, so_id: int) -> list[tuple[CustomerReceipt, Decimal]]:
    """The receipts applied to the order's invoices, oldest first, each with what it applied to them (allocations less
    what was taken off again; a reversed receipt keeps what it had applied)."""
    rows = db.execute(select(CustomerReceipt, ReceiptAllocation)
                      .join(ReceiptAllocation, (ReceiptAllocation.tenant_id == CustomerReceipt.tenant_id)
                            & (ReceiptAllocation.receipt_id == CustomerReceipt.id))
                      .join(Invoice, (Invoice.tenant_id == ReceiptAllocation.tenant_id)
                            & (Invoice.id == ReceiptAllocation.invoice_id))
                      .where(CustomerReceipt.tenant_id == tenant_id, Invoice.so_id == so_id)
                      .order_by(CustomerReceipt.id, ReceiptAllocation.id)).all()
    out: dict[int, list] = {}
    for r, a in rows:
        entry = out.setdefault(r.id, [r, ZERO])
        if a.kind != "receipt_reversal":
            entry[1] += a.amount
    return [(r, amount) for r, amount in out.values()]


def list_receipts(db: Session, tenant_id: int, customer_id: int | None, start: date | None, end: date | None,
                  status: str | None, limit: int, offset: int) -> list[CustomerReceipt]:
    """The company's receipts, newest first: of one customer, dated start to end, posted or reversed."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    q = select(CustomerReceipt).where(CustomerReceipt.tenant_id == tenant_id)
    if customer_id is not None:
        q = q.where(CustomerReceipt.customer_id == customer_id)
    if start:
        q = q.where(CustomerReceipt.receipt_date >= start)
    if end:
        q = q.where(CustomerReceipt.receipt_date <= end)
    if status:
        q = q.where(CustomerReceipt.status == status)
    q = q.options(selectinload(CustomerReceipt.allocations), selectinload(CustomerReceipt.refunds))
    return list(db.scalars(q.order_by(CustomerReceipt.receipt_date.desc(), CustomerReceipt.id.desc()).limit(limit).offset(offset)))


def get_receipt(db: Session, tenant_id: int, receipt_id: int) -> CustomerReceipt:
    """One receipt with its allocations; 404 another company's or an unknown one."""
    return _find(db, tenant_id, receipt_id)


def invoice_numbers(db: Session, tenant_id: int, receipts) -> dict[int, tuple[str, int]]:
    """{invoice id: (number, order id)} of the invoices these receipts' allocations name."""
    return {i.id: (i.number, i.so_id) for i in _invoices(db, tenant_id, {a.invoice_id for r in receipts
                                                                         for a in r.allocations}).values()}


def _targets(db: Session, ctx: Ctx, customer_id: int, allocations: list[dict] | None) -> tuple[list[Invoice], dict]:
    """The invoices a receipt's allocation may pay: those listed (each once, the customer's own: 422, 404), or the
    customer's open invoices oldest first."""
    if allocations is None:
        return [inv for inv, _ in open_invoices(db, ctx.tenant_id, customer_id)], {}
    ids = [a["invoice_id"] for a in allocations]
    if len(set(ids)) != len(ids):
        raise DomainError(422, "An invoice is listed twice")
    found = {i: inv for i, inv in _invoices(db, ctx.tenant_id, ids).items() if inv.customer_id == customer_id}
    missing = [i for i in ids if i not in found]
    if missing:
        raise DomainError(404, "Invoice not found", {"invoice_ids": missing})
    return [found[i] for i in ids], found


def allocate(db: Session, ctx: Ctx, receipt_id: int, allocations: list[dict] | None = None,
             posting_date: date | None = None) -> CustomerReceipt:
    """Applies what a receipt keeps as the customer's advance to their invoices (roadmap 1.6): those listed, each up to
    what it leaves open, or their open invoices oldest first; posts Dr 2300 / Cr 1100. 409 a reversed receipt, one
    with nothing left, allocations over what it has left, or no open invoice to take it; dated on or after the
    receipt's last posting and those of the orders it pays."""
    r = _find(db, ctx.tenant_id, receipt_id)
    partners.lock_partner(db, ctx.tenant_id, r.customer_id)
    targets, found = _targets(db, ctx, r.customer_id, allocations)
    sos, bals = _lock(db, ctx, targets)
    r = _find(db, ctx.tenant_id, receipt_id, lock=True)
    if r.status != "posted":
        raise DomainError(409, "This receipt is reversed")
    if r.unallocated <= 0:
        raise DomainError(409, "This receipt has nothing left to allocate")
    if allocations is not None and sum((a["amount"] for a in allocations), ZERO) > r.unallocated:
        raise DomainError(409, "The allocations come to more than the receipt has left",
                          {"unallocated": str(r.unallocated)})
    day = _day(db, ctx, r, posting_date, [])
    if allocations is None:
        plan = _oldest_first(targets, bals, r.unallocated, day)
    else:
        plan = [(found[a["invoice_id"]], a["amount"]) for a in allocations]
        _check(plan, bals, day)
    if not plan:
        raise DomainError(409, "No open invoice of this customer is dated on or before this day")
    finance.posting_date(db, ctx.tenant_id, day, _family(db, ctx.tenant_id, [inv.so_id for inv, _ in plan], r.id))
    total = sum((a for _, a in plan), ZERO)
    entry = finance.post_journal(db, ctx.tenant_id, "RECEIPT", r.id, f"Allocation of receipt {r.number}",
                                 [("2300", total, 0), ("1100", 0, total)], entry_date=day, user_id=ctx.user_id)
    for inv, a in plan:
        _apply(db, ctx, r, inv, a, day, "allocation", sos, bals, entry_id=entry.id)
    r.unallocated -= total
    db.flush()
    audit(db, ctx, "customer_receipt", r.id, "allocate", {
        "number": r.number, "allocations": [{"invoice": inv.number, "amount": str(a)} for inv, a in plan],
        "left": str(r.unallocated), "posting_date": day.isoformat()})
    return r


def unallocate(db: Session, ctx: Ctx, receipt_id: int, allocation_id: int, reason: str,
               posting_date: date | None = None) -> CustomerReceipt:
    """Takes one allocation off its invoice again (one keyed against the wrong invoice), back to the receipt's advance:
    posts Dr 1100 / Cr 2300, the invoice owes it again. 404 another receipt's allocation or the undoing of one; 409
    one already undone or a reversed receipt; segregation of duties as for a reversal (who made the allocation)."""
    r = _find(db, ctx.tenant_id, receipt_id)
    a = next((x for x in r.allocations if x.id == allocation_id and x.kind == "allocation"), None)
    if a is None:
        raise DomainError(404, "Allocation not found")
    partners.lock_partner(db, ctx.tenant_id, r.customer_id)
    inv = _invoices(db, ctx.tenant_id, [a.invoice_id])[a.invoice_id]
    sos, bals = _lock(db, ctx, [inv])
    r = _find(db, ctx.tenant_id, receipt_id, lock=True)
    a = next(x for x in r.allocations if x.id == allocation_id)
    if r.status != "posted":
        raise DomainError(409, "This receipt is reversed")
    if a not in standing(r):
        raise DomainError(409, "Already reversed")
    identity.ensure_may_reverse(ctx, {a.created_by})
    day = _day(db, ctx, r, posting_date, [inv.so_id])
    entry = finance.post_journal(db, ctx.tenant_id, "RECEIPT", r.id, f"Unallocation from receipt {r.number}",
                                 [("1100", a.amount, 0), ("2300", 0, a.amount)], entry_date=day, user_id=ctx.user_id)
    _apply(db, ctx, r, inv, -a.amount, day, "unallocation", sos, bals, reverses_id=a.id, entry_id=entry.id)
    r.unallocated += a.amount
    db.flush()
    audit(db, ctx, "customer_receipt", r.id, "unallocate", {"number": r.number, "allocation_id": a.id,
          "invoice": inv.number, "amount": str(a.amount), "reason": reason, "posting_date": day.isoformat()})
    return r


def _given_back(db: Session, tenant_id: int, r: CustomerReceipt) -> Decimal:
    """What credit notes moved from the receipt's allocations to its advance (its allocation rows held by a credit
    note's entry: the undone allocations less what was allocated again)."""
    held = {a.entry_id for a in r.allocations if a.entry_id is not None}
    notes = set(db.scalars(select(CreditNote.entry_id).where(CreditNote.tenant_id == tenant_id,
                                                             CreditNote.entry_id.in_(held)))) if held else set()
    return -sum((a.amount for a in r.allocations if a.entry_id in notes), ZERO)


def refund(db: Session, ctx: Ctx, receipt_id: int, amount: Decimal, method: str, reference: str | None, reason: str,
           posting_date: date | None = None) -> CustomerReceipt:
    """Gives back part or all of what a receipt keeps as the customer's advance (roadmap 1.7, part of R28): a refund
    numbered RF-26-27-000001, posted Dr 2300 / Cr 1000 (REFUND, ref the receipt), dated on or after the receipt's last
    posting. 409 a reversed receipt or more than its advance; money going out is never refunded by who posted the
    receipt (403) unless an admin, nor a receipt whose author is not recorded. The receipt as it now stands."""
    r = _find(db, ctx.tenant_id, receipt_id)
    partners.lock_partner(db, ctx.tenant_id, r.customer_id)
    r = _find(db, ctx.tenant_id, receipt_id, lock=True)
    if r.status != "posted":
        raise DomainError(409, "This receipt is reversed")
    if amount > r.unallocated:
        raise DomainError(409, "The refund exceeds the receipt's advance", {"unallocated": str(r.unallocated)})
    if not identity.allowed(ctx.role, "*"):
        if r.created_by == ctx.user_id:
            raise DomainError(403, "You cannot refund a receipt you posted")
        if r.created_by is None:
            raise DomainError(403, "Only an admin can refund a receipt whose author is not recorded")
    day = _day(db, ctx, r, posting_date, [])
    number = next_number(db, ctx.tenant_id, "RF", fy_short(day), width=6)
    entry = finance.post_journal(db, ctx.tenant_id, "REFUND", r.id, f"Refund {number} of receipt {r.number}",
                                 [("2300", amount, 0), ("1000", 0, amount)], entry_date=day, user_id=ctx.user_id)
    r.refunds.append(CustomerRefund(tenant_id=ctx.tenant_id, number=number, receipt_id=r.id, customer_id=r.customer_id,
                                    refund_date=day, amount=amount, method=method, reference=reference, reason=reason,
                                    entry_id=entry.id, created_by=ctx.user_id))
    r.unallocated -= amount
    r.refunded += amount
    db.flush()
    audit(db, ctx, "customer_receipt", r.id, "refund", {"number": r.number, "refund": number, "amount": str(amount),
          "method": method, "reference": reference, "reason": reason, "left": str(r.unallocated),
          "posting_date": day.isoformat()})
    return r


def receipts_paying(db: Session, ctx: Ctx, invoice_id: int) -> list[CustomerReceipt]:
    """The receipts with allocations on this invoice, each locked FOR UPDATE and read fresh, by id (a credit note,
    roadmap 1.7: after the invoice's balance row, before the finance settings)."""
    ids = sorted(set(db.scalars(select(ReceiptAllocation.receipt_id).where(
        ReceiptAllocation.tenant_id == ctx.tenant_id, ReceiptAllocation.invoice_id == invoice_id))))
    return [_find(db, ctx.tenant_id, i, lock=True) for i in ids]


def take_back(db: Session, ctx: Ctx, inv: Invoice, amount: Decimal, day: date, sos: dict[int, SalesOrder],
              bals: dict[int, InvoiceBalance], paying: list[CustomerReceipt], entry_id: int) -> list[dict]:
    """Takes amount of what receipts paid on the invoice off it again, back to their receipts' advances (a credit note
    on a paid invoice, roadmap 1.7): newest allocation first, each undone whole (kind credit_note) and what is not
    needed of it allocated again, dated day, in the credit note's entry (which moves it from 1100 to 2300). What was
    taken from each receipt."""
    live = sorted(((a, r) for r in paying for a in standing(r) if a.invoice_id == inv.id),
                  key=lambda x: (x[0].allocation_date, x[0].id), reverse=True)
    left, done = amount, []
    for a, r in live:
        if left <= 0:
            break
        take = min(a.amount, left)
        _apply(db, ctx, r, inv, -a.amount, day, "credit_note", sos, bals, reverses_id=a.id, entry_id=entry_id)
        if take < a.amount:
            _apply(db, ctx, r, inv, a.amount - take, day, "allocation", sos, bals, entry_id=entry_id)
        r.unallocated += take
        left -= take
        done.append({"receipt_id": r.id, "number": r.number, "amount": str(take)})
    if left:   # only data written by hand: an invoice's allocations add up to what is paid on it
        raise RuntimeError(f"invoice {inv.id}: its standing allocations do not hold {amount}")
    db.flush()
    return done


def customer_open_invoices(db: Session, ctx: Ctx, customer_id: int) -> list[Invoice]:
    """The customer's invoices with something still open, oldest first (the New receipt screen); 404 not a customer of
    this company."""
    _customer(db, ctx, customer_id)
    return [inv for inv, _ in open_invoices(db, ctx.tenant_id, customer_id)]


def advances(db: Session, tenant_id: int) -> dict:
    """Customer advances (roadmap 1.6): per customer, their posted receipts with something unallocated, oldest first;
    total, equal to the 2300 Customer Advances balance (a credit), returned with it (account_balance)."""
    found = db.scalars(select(CustomerReceipt).where(CustomerReceipt.tenant_id == tenant_id,
                                                     CustomerReceipt.status == "posted", CustomerReceipt.unallocated > 0)
                       .order_by(CustomerReceipt.receipt_date, CustomerReceipt.id)).all()
    names = {p.id: p.name for p in partners.list_partners(db, tenant_id, "customer")}
    by_customer: dict[int, list] = {}
    for r in found:
        by_customer.setdefault(r.customer_id, []).append(r)
    rows = [{"customer_id": cid, "customer": names.get(cid), "unallocated": sum((r.unallocated for r in rs), ZERO),
             "receipts": [{"id": r.id, "number": r.number, "receipt_date": r.receipt_date, "amount": r.amount,
                           "unallocated": r.unallocated} for r in rs]} for cid, rs in by_customer.items()]
    rows.sort(key=lambda x: (x["customer"] or "", x["customer_id"]))
    return {"customers": rows, "total": sum((x["unallocated"] for x in rows), ZERO),
            "account_balance": -finance.account_balance(db, tenant_id, "2300") + 0}


def advances_total(db: Session, tenant_id: int) -> Decimal:
    """What the company's posted receipts keep unallocated (the customers' advances)."""
    return sum((r.unallocated for r in db.scalars(select(CustomerReceipt).where(
        CustomerReceipt.tenant_id == tenant_id, CustomerReceipt.status == "posted",
        CustomerReceipt.unallocated > 0))), ZERO)
