"""Supplier payments (roadmap 1.10): money paid to a supplier, applied to their payable documents (posted bills, and
what a PO's receipts from before bills left payable) by allocations; what no document holds is a supplier advance
(1500 Supplier Advances, an asset), allocated later. A debit note (roadmap 1.9) on a bill that was paid takes its
allocations off, newest first, back to their payments' advances.

Books: a payment posts Dr 2000 Payables what it allocates / Dr 1500 the rest / Cr 1000 Cash its amount; allocating
an advance later posts Dr 2000 / Cr 1500, taking an allocation off again Dr 1500 / Cr 2000, all VENDOR_PAYMENT entries
of the payment. So 2000 is always what the documents leave open (their totals less their allocations and debit notes)
and 1500 what the payments leave unallocated. Each document's paid amount is its bill_balances row (bills never
change); a PO's paid is what is allocated to its documents.

Locks, one order for every path: the supplier's partner row (so two payments to one supplier never take the same
balance), then the POs of the documents touched (by id), their balance rows (by id), the payment row, the finance
settings (posting_date), the number counter last. Approving a PO locks the PO and then the partner row, but only a
draft PO, which has no documents, so no payment path waits on it."""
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

from . import service as procurement
from .models import BillBalance, PurchaseOrder, SupplierBill, SupplierDebitNote, SupplierPayment, SupplierPaymentAllocation

CENT, ZERO = Decimal("0.01"), Decimal("0.00")
AP, ADVANCES, CASH = "2000", "1500", "1000"
METHOD_OF_THE_PO_PAGE = "other"      # POST /purchase-orders/{id}/payments names no method


def _vendor(db: Session, ctx: Ctx, vendor_id: int, lock: bool = False):
    p = partners.get_partner(db, vendor_id)
    if p is None or p.tenant_id != ctx.tenant_id or p.kind != "vendor":
        raise DomainError(404, "Vendor not found")
    if lock:
        partners.lock_partner(db, ctx.tenant_id, vendor_id)
    return p


def open_of(b: BillBalance) -> Decimal:
    return b.total - b.allocated - b.debited


def payment_status(b: BillBalance) -> str:
    """unpaid, partly_paid, paid (a document of 0 is paid; one whose debit notes take off what is not paid too), or
    debited: its debit notes took all of it off (roadmap 1.9)."""
    if b.total > 0 and b.debited >= b.total:
        return "debited"
    if b.allocated + b.debited >= b.total:
        return "paid"
    return "partly_paid" if b.allocated > 0 else "unpaid"


def open_balances(db: Session, tenant_id: int, vendor_id: int, po_id: int | None = None) -> list[BillBalance]:
    """The supplier's documents (of one PO) with something still open, oldest first (due date, then date, then id). A
    reversed bill's balance is 0 and never open."""
    q = select(BillBalance).where(BillBalance.tenant_id == tenant_id, BillBalance.vendor_id == vendor_id,
                                  BillBalance.allocated + BillBalance.debited < BillBalance.total)
    if po_id is not None:
        q = q.where(BillBalance.po_id == po_id)
    return list(db.scalars(q.order_by(BillBalance.due_date, BillBalance.doc_date, BillBalance.id)))


def balances(db: Session, tenant_id: int, ids) -> dict[int, BillBalance]:
    """{balance id: its row} (reading)."""
    ids = list(ids)
    if not ids:
        return {}
    return {b.id: b for b in db.scalars(select(BillBalance).where(BillBalance.tenant_id == tenant_id,
                                                                  BillBalance.id.in_(ids)))}


def bill_balances(db: Session, tenant_id: int, bill_ids) -> dict[int, BillBalance]:
    """{bill id: its balance row} (reading): posted and reversed bills have one, held and rejected ones none."""
    ids = list(bill_ids)
    if not ids:
        return {}
    return {b.bill_id: b for b in db.scalars(select(BillBalance).where(BillBalance.tenant_id == tenant_id,
                                                                       BillBalance.bill_id.in_(ids)))}


def lock_balances(db: Session, tenant_id: int, ids) -> dict[int, BillBalance]:
    """The balance rows, locked FOR UPDATE by id and read fresh (after their POs)."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    return {b.id: b for b in db.scalars(select(BillBalance).where(BillBalance.tenant_id == tenant_id,
                                                                  BillBalance.id.in_(ids))
                                        .order_by(BillBalance.id).with_for_update()
                                        .execution_options(populate_existing=True))}


def _lock(db: Session, ctx: Ctx, bals: list[BillBalance]) -> tuple[dict[int, PurchaseOrder], dict[int, BillBalance]]:
    """Locks the POs of these documents (by id) and then their balance rows (by id), both read fresh."""
    pos = {i: procurement.get_po(db, ctx, i) for i in sorted({b.po_id for b in bals})}
    return pos, lock_balances(db, ctx.tenant_id, [b.id for b in bals])


def _oldest_first(targets: list[BillBalance], bals: dict[int, BillBalance], amount: Decimal,
                  day: date) -> list[tuple[BillBalance, Decimal]]:
    """amount spread over the documents (already oldest first) dated on or before day, each up to what it leaves open."""
    plan, left = [], amount
    for t in targets:
        b = bals[t.id]
        take = min(open_of(b), left)
        if b.doc_date > day or take <= 0:
            continue
        plan.append((b, take))
        left -= take
        if left == 0:
            break
    return plan


def _check(plan: list[tuple[BillBalance, Decimal]], numbers: dict[int, str], day: date) -> None:
    for b, amount in plan:
        if b.doc_date > day:
            raise DomainError(409, "This payment is dated before a bill it pays",
                              {"bill_id": b.bill_id, "number": numbers.get(b.id), "posted": b.doc_date.isoformat()})
        if amount > open_of(b):
            raise DomainError(409, "Allocation exceeds the bill's balance",
                              {"bill_id": b.bill_id, "number": numbers.get(b.id), "balance": str(open_of(b))})


def _apply(ctx: Ctx, p: SupplierPayment, b: BillBalance, amount: Decimal, day: date, kind: str,
           pos: dict[int, PurchaseOrder], reverses_id: int | None = None, entry_id: int | None = None) -> None:
    """One allocation row (amount > 0) or the undoing of one (amount < 0), with the document's balance and its PO's paid
    following."""
    p.allocations.append(SupplierPaymentAllocation(tenant_id=ctx.tenant_id, payment_id=p.id, balance_id=b.id, kind=kind,
                                                   amount=amount, allocation_date=day, reverses_id=reverses_id,
                                                   entry_id=entry_id, created_by=ctx.user_id))
    b.allocated += amount
    pos[b.po_id].paid += amount


def payment_ids_for_pos(db: Session, tenant_id: int, po_ids) -> list[int]:
    """The payments applied to any document of these POs (also those since taken off again)."""
    ids = list(po_ids)
    if not ids:
        return []
    return list(db.scalars(select(SupplierPaymentAllocation.payment_id).distinct()
                           .join(BillBalance, (BillBalance.tenant_id == SupplierPaymentAllocation.tenant_id)
                                 & (BillBalance.id == SupplierPaymentAllocation.balance_id))
                           .where(SupplierPaymentAllocation.tenant_id == tenant_id, BillBalance.po_id.in_(ids))
                           .order_by(SupplierPaymentAllocation.payment_id)))


def _family(db: Session, tenant_id: int, po_ids, payment_id: int | None = None) -> list[tuple[str, int]]:
    """The postings a payment's posting keeps date order with: those of every PO whose documents it pays (their
    receipts, bills, returns, debit notes and the payments applied to them) and its own."""
    refs = {ref for po_id in sorted(set(po_ids)) for ref in procurement.postings_of(db, tenant_id, po_id)}
    if payment_id is not None:
        refs.add(("VENDOR_PAYMENT", payment_id))
    return sorted(refs)


def _numbers(db: Session, tenant_id: int, bals) -> dict[int, str]:
    """{balance id: its bill's number} (documents from before bills have none)."""
    bill_ids = {b.bill_id for b in bals if b.bill_id is not None}
    if not bill_ids:
        return {}
    numbers = dict(db.execute(select(SupplierBill.id, SupplierBill.number).where(
        SupplierBill.tenant_id == tenant_id, SupplierBill.id.in_(bill_ids))).all())
    return {b.id: numbers[b.bill_id] for b in bals if b.bill_id is not None}


def _post(db: Session, ctx: Ctx, vendor_id: int, amount: Decimal, method: str, reference: str | None, day: date,
          plan: list[tuple[BillBalance, Decimal]], pos: dict[int, PurchaseOrder]) -> SupplierPayment:
    allocated = sum((a for _, a in plan), ZERO)
    number = next_number(db, ctx.tenant_id, "PV", fy_short(day), width=6)
    p = SupplierPayment(tenant_id=ctx.tenant_id, number=number, vendor_id=vendor_id, payment_date=day, amount=amount,
                        unallocated=amount - allocated, method=method, reference=reference, status="posted",
                        created_by=ctx.user_id)
    db.add(p)
    db.flush()
    entry = finance.post_journal(db, ctx.tenant_id, "VENDOR_PAYMENT", p.id, f"Supplier payment {number}",
                                 [(AP, allocated, 0), (ADVANCES, amount - allocated, 0), (CASH, 0, amount)],
                                 entry_date=day, user_id=ctx.user_id)
    p.entry_id = entry.id
    for b, a in plan:
        _apply(ctx, p, b, a, day, "allocation", pos)
    db.flush()
    numbers = _numbers(db, ctx.tenant_id, [b for b, _ in plan])
    audit(db, ctx, "supplier_payment", p.id, "create", {
        "number": number, "vendor_id": vendor_id, "amount": str(amount), "method": method, "reference": reference,
        "allocations": [{"bill": numbers.get(b.id), "po_id": b.po_id, "amount": str(a)} for b, a in plan],
        "advance": str(amount - allocated), "posting_date": day.isoformat()})
    return p


def _targets(db: Session, ctx: Ctx, vendor_id: int, allocations: list[dict] | None) -> list[BillBalance]:
    """The documents a payment's allocation may pay: the bills listed (each once, the supplier's own, posted: 422, 404,
    409), or the supplier's open documents oldest first."""
    if allocations is None:
        return open_balances(db, ctx.tenant_id, vendor_id)
    ids = [a["bill_id"] for a in allocations]
    if len(set(ids)) != len(ids):
        raise DomainError(422, "A bill is listed twice")
    found = {b.id: b for b in db.scalars(select(SupplierBill).where(SupplierBill.tenant_id == ctx.tenant_id,
                                                                    SupplierBill.id.in_(ids),
                                                                    SupplierBill.vendor_id == vendor_id))}
    missing = [i for i in ids if i not in found]
    if missing:
        raise DomainError(404, "Bill not found", {"bill_ids": missing})
    for i in ids:
        if found[i].status != "posted":
            raise DomainError(409, f"Only a posted bill can be paid (this one is {found[i].status})",
                              {"bill_id": i, "number": found[i].number})
    bals = bill_balances(db, ctx.tenant_id, ids)
    return [bals[i] for i in ids]


def _plan(targets: list[BillBalance], bals: dict[int, BillBalance], allocations: list[dict] | None, amount: Decimal,
          day: date, numbers: dict[int, str]) -> list[tuple[BillBalance, Decimal]]:
    if allocations is None:
        return _oldest_first(targets, bals, amount, day)
    plan = [(bals[t.id], a["amount"]) for t, a in zip(targets, allocations)]
    _check(plan, numbers, day)
    return plan


def create_payment(db: Session, ctx: Ctx, vendor_id: int, amount: Decimal, method: str, reference: str | None = None,
                   payment_date: date | None = None, allocations: list[dict] | None = None) -> SupplierPayment:
    """A payment to the supplier, dated payment_date (default the company's today), applied to the bills listed (each
    up to what it leaves open, in all up to the amount) or, without a list, to their open documents oldest first; the
    rest is their advance ([] keeps it all as one). 404 another company's supplier or bill, or another supplier's
    bill; 409 an allocation over a bill's balance, a bill not posted, or one posted after the payment's date; 422 a
    bill listed twice or allocations over the amount."""
    _vendor(db, ctx, vendor_id, lock=True)
    if allocations is not None and sum((a["amount"] for a in allocations), ZERO) > amount:
        raise DomainError(422, "The allocations come to more than the payment")
    targets = _targets(db, ctx, vendor_id, allocations)
    pos, bals = _lock(db, ctx, targets)
    day = finance.posting_date(db, ctx.tenant_id, payment_date)
    plan = _plan(targets, bals, allocations, amount, day, _numbers(db, ctx.tenant_id, targets))
    finance.posting_date(db, ctx.tenant_id, day, _family(db, ctx.tenant_id, [b.po_id for b, _ in plan]))
    return _post(db, ctx, vendor_id, amount, method, reference, day, plan, pos)


def pay_po(db: Session, ctx: Ctx, po_id: int, amount: Decimal, posting_date: date | None = None) -> PurchaseOrder:
    """POST /purchase-orders/{id}/payments since 1.10: a payment to the PO's supplier applied to the PO's open documents
    oldest first, up to what they leave due (as before: 409 "Nothing to pay: PO is ...", "Payment must be positive and
    not exceed the amount due"; dated on or after the PO's last posting). The PO, locked."""
    po = procurement.find_po(db, ctx.tenant_id, po_id)
    partners.lock_partner(db, ctx.tenant_id, po.vendor_id)
    po = procurement.get_po(db, ctx, po_id)
    if po.status not in ("partially_received", "received"):
        raise DomainError(409, f"Nothing to pay: PO is {po.status}")
    targets = open_balances(db, ctx.tenant_id, po.vendor_id, po.id)
    pos, bals = _lock(db, ctx, targets)
    pos[po.id] = po
    day = finance.posting_date(db, ctx.tenant_id, posting_date, procurement.postings_of(db, ctx.tenant_id, po.id))
    due = po.billed - po.debited - po.paid
    if amount <= 0 or amount > due:
        raise DomainError(409, "Payment must be positive and not exceed the amount due", {"due": str(due.quantize(CENT))})
    plan = _oldest_first(targets, bals, amount, day)
    if sum((a for _, a in plan), ZERO) != amount:   # the PO's documents are posted on or before its last posting
        raise RuntimeError(f"purchase order {po.id}: its open documents do not hold the payment of {amount}")
    p = _post(db, ctx, po.vendor_id, amount, METHOD_OF_THE_PO_PAGE, None, day, plan, pos)
    audit(db, ctx, "purchase_order", po.id, "payment", {"amount": str(amount), "posting_date": day.isoformat(),
                                                        "payment": p.number})
    return po


def _find(db: Session, tenant_id: int, payment_id: int, lock: bool = False) -> SupplierPayment:
    """The payment with its allocations, read fresh (FOR UPDATE with lock)."""
    q = select(SupplierPayment).where(SupplierPayment.tenant_id == tenant_id, SupplierPayment.id == payment_id)
    if lock:
        q = q.with_for_update()
    p = db.scalar(q.options(selectinload(SupplierPayment.allocations)).execution_options(populate_existing=True))
    if p is None:
        raise DomainError(404, "Payment not found")
    return p


def standing(p: SupplierPayment) -> list[SupplierPaymentAllocation]:
    """The payment's allocations that nothing has undone."""
    undone = {a.reverses_id for a in p.allocations if a.reverses_id is not None}
    return [a for a in p.allocations if a.kind == "allocation" and a.id not in undone]


def ensure_after(p: SupplierPayment, day: date) -> None:
    last = max([p.payment_date, *(a.allocation_date for a in p.allocations)])
    if day < last:
        raise DomainError(409, "This document already has a later posting", {"last_posting_date": last.isoformat()})


def _day(db: Session, ctx: Ctx, p: SupplierPayment, requested: date | None, po_ids) -> date:
    """posting_date() for a later posting of the payment: never before the last posting of the payment itself (a
    payment from before 1.10 included) or of the POs whose documents it touches."""
    day = finance.posting_date(db, ctx.tenant_id, requested, _family(db, ctx.tenant_id, po_ids, p.id))
    ensure_after(p, day)
    return day


def _taken_back(db: Session, tenant_id: int, p: SupplierPayment) -> Decimal:
    """What debit notes moved from the payment's allocations to its advance (its allocation rows held by a debit note's
    entry: the undone allocations less what was allocated again)."""
    held = {a.entry_id for a in p.allocations if a.entry_id is not None}
    notes = set(db.scalars(select(SupplierDebitNote.entry_id).where(SupplierDebitNote.tenant_id == tenant_id,
                                                                    SupplierDebitNote.entry_id.in_(held)))) if held else set()
    return -sum((a.amount for a in p.allocations if a.entry_id in notes), ZERO)


def reverse_payment(db: Session, ctx: Ctx, payment_id: int, reason: str, posting_date: date | None = None,
                    only_po: int | None = None) -> tuple[SupplierPayment, date]:
    """Undoes a whole payment (a cheque that bounced, one keyed against the wrong supplier): each of its entries not yet
    reversed is (finance.reverse_entry), each allocation still standing is undone, so its documents owe it again and its
    advance is gone. 409 "Already reversed"; segregation of duties (identity.ensure_may_reverse); never dated before
    the payment's last posting. only_po (the PO page's reversal): 409 unless the payment pays only that PO.
    A debit note that took part of what the payment paid back to its advance moved it from 2000 to 1500 in the debit
    note's entry, which the payment's own entries do not hold (as R30 for receipts): a VENDOR_PAYMENT entry dated day
    moves it back (Dr 2000 / Cr 1500), so the payment takes out of 1500 exactly the advance it kept."""
    p = _find(db, ctx.tenant_id, payment_id)
    partners.lock_partner(db, ctx.tenant_id, p.vendor_id)
    p = _find(db, ctx.tenant_id, payment_id)
    live = standing(p)
    found = balances(db, ctx.tenant_id, {a.balance_id for a in live})
    pos, bals = _lock(db, ctx, list(found.values()))
    p = _find(db, ctx.tenant_id, payment_id, lock=True)
    if p.status == "reversed":
        raise DomainError(409, "Already reversed")
    if only_po is not None and (p.unallocated or any(b.po_id != only_po for b in bals.values())):
        raise DomainError(409, "This payment pays other documents too: reverse it as a payment",
                          {"payment_id": p.id, "number": p.number})
    identity.ensure_may_reverse(ctx, {p.created_by})
    day = _day(db, ctx, p, posting_date, [b.po_id for b in bals.values()])
    entries = {p.entry_id} | {e["id"] for e in finance.postings(db, ctx.tenant_id, "VENDOR_PAYMENT", p.id)
                              if not e["reversed"]}
    for entry_id in sorted(entries):
        finance.reverse_entry(db, ctx, entry_id, f"Reversal of supplier payment {p.number}", entry_date=day)
    taken = _taken_back(db, ctx.tenant_id, p)
    if taken:
        finance.post_journal(db, ctx.tenant_id, "VENDOR_PAYMENT", p.id,
                             f"Reversal of supplier payment {p.number}: what debit notes gave back to its advance",
                             [(AP, taken, 0), (ADVANCES, 0, taken)], entry_date=day, user_id=ctx.user_id)
    for a in live:
        _apply(ctx, p, bals[a.balance_id], -a.amount, day, "payment_reversal", pos, reverses_id=a.id)
    p.status, p.unallocated = "reversed", ZERO
    db.flush()
    audit(db, ctx, "supplier_payment", p.id, "reverse", {"number": p.number, "reason": reason, "amount": str(p.amount),
          "allocations": [{"allocation_id": a.id, "amount": str(a.amount)} for a in live], "posting_date": day.isoformat()})
    return p, day


def po_payments(db: Session, tenant_id: int, po_id: int) -> list[tuple[SupplierPayment, Decimal]]:
    """The payments applied to the PO's documents, oldest first, each with what it applied to them (allocations less
    what was taken off again; a reversed payment keeps what it had applied)."""
    rows = db.execute(select(SupplierPayment, SupplierPaymentAllocation)
                      .join(SupplierPaymentAllocation, (SupplierPaymentAllocation.tenant_id == SupplierPayment.tenant_id)
                            & (SupplierPaymentAllocation.payment_id == SupplierPayment.id))
                      .join(BillBalance, (BillBalance.tenant_id == SupplierPaymentAllocation.tenant_id)
                            & (BillBalance.id == SupplierPaymentAllocation.balance_id))
                      .where(SupplierPayment.tenant_id == tenant_id, BillBalance.po_id == po_id)
                      .order_by(SupplierPayment.payment_date, SupplierPayment.id, SupplierPaymentAllocation.id)).all()
    out: dict[int, list] = {}
    for p, a in rows:
        entry = out.setdefault(p.id, [p, ZERO])
        if a.kind != "payment_reversal":
            entry[1] += a.amount
    return [(p, amount) for p, amount in out.values()]


def reverse_po_payment(db: Session, ctx: Ctx, po_id: int, payment_id: int, reason: str,
                       posting_date: date | None = None) -> PurchaseOrder:
    """Undoes one payment of the PO (payment_id: its journal entry, as the PO's payments list gives it): its payment
    document is reversed, so the PO owes it again. 404 a payment that is not one of this PO's; 409 a payment that pays
    other documents too (reverse it as a payment)."""
    po = procurement.find_po(db, ctx.tenant_id, po_id)
    found = next(((p, a) for p, a in po_payments(db, ctx.tenant_id, po.id) if p.entry_id == payment_id), None)
    if found is None:
        raise DomainError(404, "Payment not found")
    _, day = reverse_payment(db, ctx, found[0].id, reason, posting_date, only_po=po.id)
    po = procurement.get_po(db, ctx, po_id)
    audit(db, ctx, "purchase_order", po.id, "reverse_payment", {"payment_id": payment_id, "reason": reason,
          "amount": str(found[1]), "posting_date": day.isoformat()})
    return po


def list_payments(db: Session, tenant_id: int, vendor_id: int | None, start: date | None, end: date | None,
                  status: str | None, limit: int, offset: int) -> list[SupplierPayment]:
    """The company's supplier payments, newest first: of one supplier, dated start to end, posted or reversed."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    q = select(SupplierPayment).where(SupplierPayment.tenant_id == tenant_id)
    if vendor_id is not None:
        q = q.where(SupplierPayment.vendor_id == vendor_id)
    if start:
        q = q.where(SupplierPayment.payment_date >= start)
    if end:
        q = q.where(SupplierPayment.payment_date <= end)
    if status:
        q = q.where(SupplierPayment.status == status)
    q = q.options(selectinload(SupplierPayment.allocations))
    return list(db.scalars(q.order_by(SupplierPayment.payment_date.desc(), SupplierPayment.id.desc())
                           .limit(limit).offset(offset)))


def get_payment(db: Session, tenant_id: int, payment_id: int) -> SupplierPayment:
    """One payment with its allocations; 404 another company's or an unknown one."""
    return _find(db, tenant_id, payment_id)


def documents(db: Session, tenant_id: int, payments) -> dict[int, dict]:
    """{balance id: {bill_id, number, vendor_ref, po_id, po_number, kind}} of the documents these payments' allocations
    name."""
    bals = balances(db, tenant_id, {a.balance_id for p in payments for a in p.allocations})
    bills = {b.id: b for b in db.scalars(select(SupplierBill).where(
        SupplierBill.tenant_id == tenant_id, SupplierBill.id.in_({b.bill_id for b in bals.values() if b.bill_id})))} \
        if bals else {}
    pos = dict(db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(
        PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.id.in_({b.po_id for b in bals.values()}))).all()) if bals else {}
    return {i: {"kind": b.kind, "bill_id": b.bill_id, "number": bills[b.bill_id].number if b.bill_id else None,
                "vendor_ref": bills[b.bill_id].vendor_ref if b.bill_id else None, "po_id": b.po_id,
                "po_number": pos.get(b.po_id)} for i, b in bals.items()}


def allocate(db: Session, ctx: Ctx, payment_id: int, allocations: list[dict] | None = None,
             posting_date: date | None = None) -> SupplierPayment:
    """Applies what a payment keeps as the supplier's advance to their documents (roadmap 1.10): the bills listed, each
    up to what it leaves open, or their open documents oldest first; posts Dr 2000 / Cr 1500. 409 a reversed payment,
    one with nothing left, allocations over what it has left, or no open document to take it; dated on or after the
    payment's last posting and those of the POs it pays."""
    p = _find(db, ctx.tenant_id, payment_id)
    partners.lock_partner(db, ctx.tenant_id, p.vendor_id)
    targets = _targets(db, ctx, p.vendor_id, allocations)
    pos, bals = _lock(db, ctx, targets)
    p = _find(db, ctx.tenant_id, payment_id, lock=True)
    if p.status != "posted":
        raise DomainError(409, "This payment is reversed")
    if p.unallocated <= 0:
        raise DomainError(409, "This payment has nothing left to allocate")
    if allocations is not None and sum((a["amount"] for a in allocations), ZERO) > p.unallocated:
        raise DomainError(409, "The allocations come to more than the payment has left",
                          {"unallocated": str(p.unallocated)})
    day = _day(db, ctx, p, posting_date, [])
    plan = _plan(targets, bals, allocations, p.unallocated, day, _numbers(db, ctx.tenant_id, targets))
    if not plan:
        raise DomainError(409, "No open bill of this supplier is dated on or before this day")
    finance.posting_date(db, ctx.tenant_id, day, _family(db, ctx.tenant_id, [b.po_id for b, _ in plan], p.id))
    total = sum((a for _, a in plan), ZERO)
    entry = finance.post_journal(db, ctx.tenant_id, "VENDOR_PAYMENT", p.id, f"Allocation of supplier payment {p.number}",
                                 [(AP, total, 0), (ADVANCES, 0, total)], entry_date=day, user_id=ctx.user_id)
    for b, a in plan:
        _apply(ctx, p, b, a, day, "allocation", pos, entry_id=entry.id)
    p.unallocated -= total
    db.flush()
    numbers = _numbers(db, ctx.tenant_id, [b for b, _ in plan])
    audit(db, ctx, "supplier_payment", p.id, "allocate", {
        "number": p.number, "allocations": [{"bill": numbers.get(b.id), "po_id": b.po_id, "amount": str(a)}
                                            for b, a in plan],
        "left": str(p.unallocated), "posting_date": day.isoformat()})
    return p


def unallocate(db: Session, ctx: Ctx, payment_id: int, allocation_id: int, reason: str,
               posting_date: date | None = None) -> SupplierPayment:
    """Takes one allocation off its document again (one keyed against the wrong bill), back to the payment's advance:
    posts Dr 1500 / Cr 2000, the document owes it again. 404 another payment's allocation or the undoing of one; 409
    one already undone or a reversed payment; segregation of duties as for a reversal (who made the allocation)."""
    p = _find(db, ctx.tenant_id, payment_id)
    a = next((x for x in p.allocations if x.id == allocation_id and x.kind == "allocation"), None)
    if a is None:
        raise DomainError(404, "Allocation not found")
    partners.lock_partner(db, ctx.tenant_id, p.vendor_id)
    b = balances(db, ctx.tenant_id, [a.balance_id])[a.balance_id]
    pos, bals = _lock(db, ctx, [b])
    p = _find(db, ctx.tenant_id, payment_id, lock=True)
    a = next(x for x in p.allocations if x.id == allocation_id)
    if p.status != "posted":
        raise DomainError(409, "This payment is reversed")
    if a not in standing(p):
        raise DomainError(409, "Already reversed")
    identity.ensure_may_reverse(ctx, {a.created_by})
    day = _day(db, ctx, p, posting_date, [b.po_id])
    entry = finance.post_journal(db, ctx.tenant_id, "VENDOR_PAYMENT", p.id, f"Unallocation from supplier payment {p.number}",
                                 [(ADVANCES, a.amount, 0), (AP, 0, a.amount)], entry_date=day, user_id=ctx.user_id)
    _apply(ctx, p, bals[b.id], -a.amount, day, "unallocation", pos, reverses_id=a.id, entry_id=entry.id)
    p.unallocated += a.amount
    db.flush()
    audit(db, ctx, "supplier_payment", p.id, "unallocate", {"number": p.number, "allocation_id": a.id,
          "balance_id": b.id, "amount": str(a.amount), "reason": reason, "posting_date": day.isoformat()})
    return p


def payments_paying(db: Session, ctx: Ctx, balance_ids) -> list[SupplierPayment]:
    """The payments with allocations on these documents, each locked FOR UPDATE and read fresh, by id (a debit note,
    roadmap 1.9: after the balance rows, before the finance settings)."""
    ids = list(balance_ids)
    if not ids:
        return []
    found = sorted(set(db.scalars(select(SupplierPaymentAllocation.payment_id).where(
        SupplierPaymentAllocation.tenant_id == ctx.tenant_id, SupplierPaymentAllocation.balance_id.in_(ids)))))
    return [_find(db, ctx.tenant_id, i, lock=True) for i in found]


def take_back(ctx: Ctx, b: BillBalance, amount: Decimal, day: date, pos: dict[int, PurchaseOrder],
              paying: list[SupplierPayment], entry_id: int) -> list[dict]:
    """Takes amount of what payments paid on the document off it again, back to their payments' advances (a debit note
    on a paid bill, roadmap 1.9): newest allocation first, each undone whole (kind debit_note) and what is not needed of
    it allocated again, dated day, in the debit note's entry (which moves it from 2000 to 1500). What was taken from
    each payment."""
    live = sorted(((a, p) for p in paying for a in standing(p) if a.balance_id == b.id),
                  key=lambda x: (x[0].allocation_date, x[0].id), reverse=True)
    left, done = amount, []
    for a, p in live:
        if left <= 0:
            break
        take = min(a.amount, left)
        _apply(ctx, p, b, -a.amount, day, "debit_note", pos, reverses_id=a.id, entry_id=entry_id)
        if take < a.amount:
            _apply(ctx, p, b, a.amount - take, day, "allocation", pos, entry_id=entry_id)
        p.unallocated += take
        left -= take
        done.append({"payment_id": p.id, "number": p.number, "amount": str(take)})
    if left:   # only data written by hand: a document's allocations add up to what is paid on it
        raise RuntimeError(f"bill balance {b.id}: its standing allocations do not hold {amount}")
    return done


def vendor_open_documents(db: Session, ctx: Ctx, vendor_id: int) -> list[tuple[BillBalance, SupplierBill | None, str]]:
    """The supplier's documents with something still open, oldest due first (the New payment screen), each with its
    bill (none for what receipts from before bills left payable) and its PO's number; 404 not a supplier of this
    company."""
    _vendor(db, ctx, vendor_id)
    found = open_balances(db, ctx.tenant_id, vendor_id)
    bills = {b.id: b for b in db.scalars(select(SupplierBill).where(
        SupplierBill.tenant_id == ctx.tenant_id, SupplierBill.id.in_([b.bill_id for b in found if b.bill_id])))} \
        if found else {}
    pos = dict(db.execute(select(PurchaseOrder.id, PurchaseOrder.number).where(
        PurchaseOrder.tenant_id == ctx.tenant_id, PurchaseOrder.id.in_({b.po_id for b in found}))).all()) if found else {}
    return [(b, bills.get(b.bill_id), pos[b.po_id]) for b in found]


def advances(db: Session, tenant_id: int) -> dict:
    """Supplier advances (roadmap 1.10): per supplier, their posted payments with something unallocated, oldest first;
    total, equal to the 1500 Supplier Advances balance (a debit), returned with it (account_balance) and compared
    (matches)."""
    found = db.scalars(select(SupplierPayment).where(SupplierPayment.tenant_id == tenant_id,
                                                     SupplierPayment.status == "posted", SupplierPayment.unallocated > 0)
                       .order_by(SupplierPayment.payment_date, SupplierPayment.id)).all()
    names = {p.id: p.name for p in partners.list_partners(db, tenant_id, "vendor")}
    by_vendor: dict[int, list] = {}
    for p in found:
        by_vendor.setdefault(p.vendor_id, []).append(p)
    rows = [{"vendor_id": vid, "vendor": names.get(vid), "unallocated": sum((p.unallocated for p in ps), ZERO),
             "payments": [{"id": p.id, "number": p.number, "payment_date": p.payment_date, "amount": p.amount,
                           "unallocated": p.unallocated} for p in ps]} for vid, ps in by_vendor.items()]
    rows.sort(key=lambda x: (x["vendor"] or "", x["vendor_id"]))
    total = sum((x["unallocated"] for x in rows), ZERO)
    balance = finance.account_balance(db, tenant_id, ADVANCES) + 0
    return {"vendors": rows, "total": total, "account_balance": balance, "matches": total == balance}
