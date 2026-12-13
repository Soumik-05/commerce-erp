from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import next_number
from app.core.types import MAX_DOC_TOTAL
from app.modules.catalog import service as catalog
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory
from app.modules.partners import service as partners

from .models import POLine, PurchaseOrder

CENT = Decimal("0.01")


def _postings(po_id: int) -> list[tuple[str, int]]:
    """The journal entries of a PO: its postings, kept in date order."""
    return [("PO_RECEIPT", po_id), ("SUPPLIER_PAYMENT", po_id)]


def create_po(db: Session, ctx: Ctx, vendor_id: int, lines: list[dict]) -> PurchaseOrder:
    vendor = partners.get_partner(db, vendor_id)
    if not vendor or vendor.tenant_id != ctx.tenant_id or vendor.kind != "vendor":
        raise DomainError(404, "Vendor not found")
    catalog.ensure_items(db, ctx.tenant_id, [l["item_id"] for l in lines])
    po = PurchaseOrder(tenant_id=ctx.tenant_id, vendor_id=vendor_id, created_by=ctx.user_id,
                       number=next_number(db, ctx.tenant_id, "PO"))
    for ln in lines:
        po.lines.append(POLine(item_id=ln["item_id"], qty=ln["qty"], unit_price=ln["unit_price"]))
    raw_total = sum((ln["qty"] * ln["unit_price"] for ln in lines), Decimal("0"))
    if raw_total > MAX_DOC_TOTAL:
        raise DomainError(422, "Order total is too large")
    po.total = raw_total.quantize(CENT)
    db.add(po)
    db.flush()
    audit(db, ctx, "purchase_order", po.id, "create", {"total": str(po.total)})
    return po


def get_po(db: Session, ctx: Ctx, po_id: int, lock: bool = True) -> PurchaseOrder:
    q = select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == ctx.tenant_id)
    q = q.with_for_update() if lock else q
    po = db.scalar(q.execution_options(populate_existing=True))  # fresh row, locked until commit
    if not po:
        raise DomainError(404, "Purchase order not found")
    return po


def list_pos(db: Session, tenant_id: int, status: str | None, vendor_id: int | None, limit: int, offset: int):
    """Newest first, lines loaded."""
    q = select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant_id)
    if status:
        q = q.where(PurchaseOrder.status == status)
    if vendor_id is not None:
        q = q.where(PurchaseOrder.vendor_id == vendor_id)
    q = q.options(selectinload(PurchaseOrder.lines))
    return db.scalars(q.order_by(PurchaseOrder.id.desc()).limit(limit).offset(offset))


def find_po(db: Session, tenant_id: int, po_id: int) -> PurchaseOrder:
    """For reading: no lock, lines loaded."""
    q = select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == tenant_id)
    po = db.scalar(q.options(selectinload(PurchaseOrder.lines)))
    if not po:
        raise DomainError(404, "Purchase order not found")
    return po


def _recent_approved_total(db: Session, ctx: Ctx, vendor_id: int, hours: int = 24) -> Decimal:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    total = db.scalar(select(func.coalesce(func.sum(PurchaseOrder.total), 0)).where(
        PurchaseOrder.tenant_id == ctx.tenant_id, PurchaseOrder.vendor_id == vendor_id,
        PurchaseOrder.approved_at >= since, PurchaseOrder.status != "cancelled"))
    return Decimal(str(total))


def approve_po(db: Session, ctx: Ctx, po_id: int) -> PurchaseOrder:
    po = get_po(db, ctx, po_id)
    if po.status != "draft":
        raise DomainError(409, f"Cannot approve a PO in status {po.status}")
    if not identity.allowed(ctx.role, "*"):
        if po.created_by == ctx.user_id:
            raise DomainError(403, "You cannot approve your own PO")  # segregation of duties
        # Serialise approvals per vendor: without this lock two concurrent approvals each miss the other's
        # uncommitted approval and both pass the cumulative limit.
        partners.lock_partner(db, ctx.tenant_id, po.vendor_id)
        threshold = identity.tenant_settings(db, ctx.tenant_id).po_approval_threshold
        # cumulative per vendor over 24h, so splitting one big PO into small ones doesn't dodge the limit
        if po.total + _recent_approved_total(db, ctx, po.vendor_id) > threshold:
            raise DomainError(403, "Approval limit exceeded for this vendor (24h cumulative); needs an admin")
    po.status, po.approved_by = "approved", ctx.user_id
    po.approved_at = datetime.now(timezone.utc)
    audit(db, ctx, "purchase_order", po.id, "approve")
    return po


def receive_po(db: Session, ctx: Ctx, po_id: int, warehouse_id: int,
               receipts: list[dict], posting_date: date | None = None) -> PurchaseOrder:
    po = get_po(db, ctx, po_id)
    if po.status not in ("approved", "partially_received"):
        raise DomainError(409, f"Cannot receive against a PO in status {po.status}")
    inventory.ensure_warehouse(db, ctx.tenant_id, warehouse_id)
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    by_id = {ln.id: ln for ln in po.lines}
    unknown = [r["line_id"] for r in receipts if r["line_id"] not in by_id]
    if unknown:
        raise DomainError(422, f"Line {unknown[0]} is not on this PO")
    inventory.lock_balances(db, ctx.tenant_id, receipts=[(by_id[r["line_id"]].item_id, warehouse_id) for r in receipts])
    total = Decimal("0")
    for r in sorted(receipts, key=lambda r: by_id[r["line_id"]].item_id):  # rows locked above; ledger in item order
        ln = by_id[r["line_id"]]
        if r["qty"] <= 0 or ln.received_qty + r["qty"] > ln.qty:
            raise DomainError(409, "Receipt exceeds ordered quantity", {"line_id": ln.id})
        total += inventory.receive(db, ctx, ln.item_id, warehouse_id, r["qty"], ln.unit_price,
                                   "PO_RECEIPT", po.id, entry_date=day)
        ln.received_qty += r["qty"]
    finance.post_journal(db, ctx.tenant_id, "PO_RECEIPT", po.id, f"Goods received {po.number}",
                         [("1200", total, 0), ("2000", 0, total)], entry_date=day, user_id=ctx.user_id)
    po.status = "received" if all(l.received_qty == l.qty for l in po.lines) else "partially_received"
    audit(db, ctx, "purchase_order", po.id, "receive", {"value": str(total), "posting_date": day.isoformat()})
    return po


def reject_po(db: Session, ctx: Ctx, po_id: int, reason: str) -> PurchaseOrder:
    """A draft PO that an approver declines. Terminal; the reason is kept in the audit log."""
    po = get_po(db, ctx, po_id)
    if po.status != "draft":
        raise DomainError(409, f"Only draft POs can be rejected (this one is {po.status})")
    po.status = "rejected"
    audit(db, ctx, "purchase_order", po.id, "reject", {"reason": reason})
    return po


def cancel_po(db: Session, ctx: Ctx, po_id: int, reason: str) -> PurchaseOrder:
    """Creator (or an admin) withdraws a PO that has not received anything yet."""
    po = get_po(db, ctx, po_id)
    if po.status not in ("draft", "approved"):
        raise DomainError(409, f"Cannot cancel a PO in status {po.status}")
    if po.created_by != ctx.user_id and not identity.allowed(ctx.role, "*"):
        raise DomainError(403, "Only the creator or an admin can cancel a PO")
    if any(ln.received_qty > 0 for ln in po.lines):
        raise DomainError(409, "Goods were already received against this PO")
    po.status = "cancelled"
    audit(db, ctx, "purchase_order", po.id, "cancel", {"reason": reason})
    return po


def received_value(db: Session, ctx: Ctx, po_id: int) -> Decimal:
    """What we owe for goods actually received, taken from the stock ledger (the same figures the
    receipt journals used), so payable can never drift from the books by a rounding cent."""
    return inventory.ledger_value(db, ctx.tenant_id, "PO_RECEIPT", po_id)


def pay_vendor(db: Session, ctx: Ctx, po_id: int, amount: Decimal, posting_date: date | None = None) -> PurchaseOrder:
    """Supplier payment: Dr Accounts Payable / Cr Cash. Only for goods already received."""
    po = get_po(db, ctx, po_id)
    if po.status not in ("partially_received", "received"):
        raise DomainError(409, f"Nothing to pay: PO is {po.status}")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    due = received_value(db, ctx, po.id) - po.paid
    if amount <= 0 or amount > due:
        raise DomainError(409, "Payment must be positive and not exceed the amount due", {"due": str(due)})
    finance.post_journal(db, ctx.tenant_id, "SUPPLIER_PAYMENT", po.id, f"Supplier payment {po.number}",
                         [("2000", amount, 0), ("1000", 0, amount)], entry_date=day, user_id=ctx.user_id)
    po.paid += amount
    audit(db, ctx, "purchase_order", po.id, "payment", {"amount": str(amount), "posting_date": day.isoformat()})
    return po


def payments(db: Session, tenant_id: int, po_id: int) -> list[dict]:
    """The PO's supplier payments, oldest first: id (its journal entry), posting_date, amount and reversed."""
    po = find_po(db, tenant_id, po_id)
    return [{k: p[k] for k in ("id", "posting_date", "amount", "reversed")}
            for p in finance.postings(db, tenant_id, "SUPPLIER_PAYMENT", po.id)]


def reverse_payment(db: Session, ctx: Ctx, po_id: int, payment_id: int, reason: str,
                    posting_date: date | None = None) -> PurchaseOrder:
    """Undoes one supplier payment: Dr Cash / Cr Payables, the amount owed to the supplier again."""
    po = get_po(db, ctx, po_id)
    payment = next((p for p in finance.postings(db, ctx.tenant_id, "SUPPLIER_PAYMENT", po.id) if p["id"] == payment_id),
                   None)
    if payment is None:
        raise DomainError(404, "Payment not found")
    if payment["reversed"]:
        raise DomainError(409, "Already reversed")
    identity.ensure_may_reverse(ctx, {payment["user_id"]})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    finance.reverse_entry(db, ctx, payment_id, f"Reversal of supplier payment {po.number}", entry_date=day)
    po.paid -= payment["amount"]
    audit(db, ctx, "purchase_order", po.id, "reverse_payment", {"payment_id": payment_id, "reason": reason,
          "amount": str(payment["amount"]), "posting_date": day.isoformat()})
    return po
