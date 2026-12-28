import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, selectinload

from app.core import gst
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

from .models import (PO_CYCLE, GoodsReceipt, GoodsReceiptLine, POLine, PurchaseOrder, SupplierBill, SupplierBillLine,
                     SupplierDebitNote, VendorReturn, VendorReturnLine)

CENT, Q4 = Decimal("0.01"), Decimal("0.0001")
GRNI, AP, PPV = "2200", "2000", "5100"   # Goods Received Not Invoiced, Accounts Payable, Purchase Price Variance
NOT_BILLABLE = "Bill exceeds received, unbilled quantity"
GSTIN_MISSING = "Set the company's GSTIN in company settings first"
UNREGISTERED = "An unregistered supplier charges no GST"
INPUT_TAX = (("1401", "cgst"), ("1402", "sgst"), ("1403", "igst"))   # input tax credit: CGST, SGST/UTGST, IGST
_NOT_IN_KEY = re.compile(r"[\s\-\u2010-\u2015./\\]")    # spaces, dashes, dots and slashes


def _postings(po_id: int) -> list[tuple[str, int]]:
    """The journal entries of a PO: its postings, kept in date order."""
    return [("PO_RECEIPT", po_id), ("SUPPLIER_BILL", po_id), ("SUPPLIER_PAYMENT", po_id), ("VENDOR_RETURN", po_id),
            ("DEBIT_NOTE", po_id)]


def invoice_key(ref: str) -> str:
    """A supplier's invoice number as compared for duplicates: upper case, without spaces, dashes, dots and slashes, so
    "INV-001", "inv 001" and "INV001" are one bill."""
    return _NOT_IN_KEY.sub("", ref).upper()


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


def list_pos(db: Session, tenant_id: int, status: str | None, vendor_id: int | None, limit: int, offset: int,
             cycle: str | None = None):
    """(PO, its cycle) pairs, newest first, lines loaded; status and cycle filter when given."""
    q = select(PurchaseOrder, PO_CYCLE).where(PurchaseOrder.tenant_id == tenant_id)
    if status:
        q = q.where(PurchaseOrder.status == status)
    if cycle:
        q = q.where(PO_CYCLE == cycle)
    if vendor_id is not None:
        q = q.where(PurchaseOrder.vendor_id == vendor_id)
    q = q.options(selectinload(PurchaseOrder.lines))
    return db.execute(q.order_by(PurchaseOrder.id.desc()).limit(limit).offset(offset)).all()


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
    total, lines = Decimal("0"), []
    for r in sorted(receipts, key=lambda r: by_id[r["line_id"]].item_id):  # rows locked above; ledger in item order
        ln = by_id[r["line_id"]]
        if r["qty"] <= 0 or ln.received_qty + r["qty"] > ln.qty:
            raise DomainError(409, "Receipt exceeds ordered quantity", {"line_id": ln.id})
        moved = inventory.receive(db, ctx, ln.item_id, warehouse_id, r["qty"], ln.unit_price,
                                  "PO_RECEIPT", po.id, entry_date=day)
        total += moved.value
        lines.append(GoodsReceiptLine(po_line_id=ln.id, item_id=ln.item_id, qty=r["qty"], value=moved.value,
                                      ledger_id=moved.ledger_id))
        ln.received_qty += r["qty"]
    entry = finance.post_journal(db, ctx.tenant_id, "PO_RECEIPT", po.id, f"Goods received {po.number}",
                                 [("1200", total, 0), (GRNI, 0, total)], entry_date=day, user_id=ctx.user_id)
    receipt = GoodsReceipt(tenant_id=ctx.tenant_id, number=next_number(db, ctx.tenant_id, "GRN"), po_id=po.id,
                           warehouse_id=warehouse_id, entry_date=day, value=total, entry_id=entry.id,
                           created_by=ctx.user_id, lines=lines)
    db.add(receipt)
    db.flush()
    po.status = "received" if all(l.received_qty == l.qty for l in po.lines) else "partially_received"
    audit(db, ctx, "purchase_order", po.id, "receive", {"receipt_id": receipt.id, "number": receipt.number,
          "value": str(total), "posting_date": day.isoformat()})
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


def pay_vendor(db: Session, ctx: Ctx, po_id: int, amount: Decimal, posting_date: date | None = None) -> PurchaseOrder:
    """Supplier payment: Dr Accounts Payable / Cr Cash, up to the billed, unpaid amount (posted bills, and receipts
    posted before bills existed, less what debit notes took off them, roadmap 1.9)."""
    po = get_po(db, ctx, po_id)
    if po.status not in ("partially_received", "received"):
        raise DomainError(409, f"Nothing to pay: PO is {po.status}")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    due = po.billed - po.debited - po.paid
    if amount <= 0 or amount > due:
        raise DomainError(409, "Payment must be positive and not exceed the amount due", {"due": str(due.quantize(CENT))})
    finance.post_journal(db, ctx.tenant_id, "SUPPLIER_PAYMENT", po.id, f"Supplier payment {po.number}",
                         [(AP, amount, 0), ("1000", 0, amount)], entry_date=day, user_id=ctx.user_id)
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


def receipts(db: Session, tenant_id: int, po_id: int) -> list[GoodsReceipt]:
    """The PO's goods receipts, oldest first, lines loaded (none for receipts made before these records existed)."""
    po = find_po(db, tenant_id, po_id)
    return list(db.scalars(select(GoodsReceipt).where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.po_id == po.id)
                           .options(selectinload(GoodsReceipt.lines)).order_by(GoodsReceipt.id)))


def reverse_receipt(db: Session, ctx: Ctx, po_id: int, receipt_id: int, reason: str,
                    posting_date: date | None = None) -> PurchaseOrder:
    """Undoes one receipt: its stock goes back out at the value it came in with, its entry is reversed (Dr GRNI, or Dr
    Payables for a receipt from before bills, / Cr Inventory) and its quantities count as not received; the PO is
    approved or partially received again. 409 if some of a received item has left that warehouse since (the stock may
    have been used: a return to the vendor corrects that, roadmap 1.9); if goods were returned to the vendor against it
    (1.9); if a line would keep more billed than received (its bills go first); or, for a receipt from before bills, if
    the PO would be paid more than it then owes."""
    po = get_po(db, ctx, po_id)
    receipt = db.scalar(select(GoodsReceipt).where(GoodsReceipt.tenant_id == ctx.tenant_id, GoodsReceipt.id == receipt_id,
                                                   GoodsReceipt.po_id == po.id)
                        .with_for_update().execution_options(populate_existing=True))
    if receipt is None:
        raise DomainError(404, "Receipt not found")
    if receipt.status == "reversed":
        raise DomainError(409, "Already reversed")
    identity.ensure_may_reverse(ctx, {receipt.created_by})
    by_id = {ln.id: ln for ln in po.lines}
    sent_back = db.scalar(select(VendorReturn.number).join(VendorReturnLine, and_(
        VendorReturnLine.tenant_id == VendorReturn.tenant_id, VendorReturnLine.return_id == VendorReturn.id))
        .where(VendorReturn.tenant_id == ctx.tenant_id, VendorReturn.status == "posted",
               VendorReturnLine.receipt_line_id.in_([ln.id for ln in receipt.lines])).limit(1))
    if sent_back:
        raise DomainError(409, "This receipt has returns to vendor", {"return": sent_back})
    if receipt.payable_at_receipt:                   # counted as billed: the PO owes less after it
        payable_after = po.billed - receipt.value
        if payable_after < po.paid + po.debited:
            raise DomainError(409, "Reverse the supplier payments first",
                              {"paid": str(po.paid.quantize(CENT)), "payable_after": str(payable_after.quantize(CENT))})
    else:
        for ln in receipt.lines:
            pl = by_id[ln.po_line_id]
            if pl.received_qty - ln.qty - pl.returned_qty < pl.billed_qty - pl.debited_qty:
                raise DomainError(409, "Reverse the supplier bills first", {
                    "line_id": pl.id, "billed": str((pl.billed_qty - pl.debited_qty).quantize(Q4)),
                    "received_after": str((pl.received_qty - ln.qty - pl.returned_qty).quantize(Q4))})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    inventory.reverse(db, ctx, [ln.ledger_id for ln in receipt.lines], entry_date=day)
    finance.reverse_entry(db, ctx, receipt.entry_id, f"Reversal of receipt {receipt.number}", entry_date=day)
    for ln in receipt.lines:
        by_id[ln.po_line_id].received_qty -= ln.qty
        if receipt.payable_at_receipt:
            by_id[ln.po_line_id].billed_qty -= ln.qty
    if receipt.payable_at_receipt:
        po.billed -= receipt.value
    po.status = "approved" if all(ln.received_qty == 0 for ln in po.lines) else "partially_received"
    receipt.status = "reversed"
    audit(db, ctx, "purchase_order", po.id, "reverse_receipt", {"receipt_id": receipt.id, "number": receipt.number,
          "reason": reason, "value": str(receipt.value), "posting_date": day.isoformat()})
    return po


# ---- supplier bills (three-way match: PO line, receipt, bill)
def bills(db: Session, tenant_id: int, po_id: int) -> list[SupplierBill]:
    """The PO's supplier bills, oldest first, lines loaded."""
    po = find_po(db, tenant_id, po_id)
    return list(db.scalars(select(SupplierBill).where(SupplierBill.tenant_id == tenant_id, SupplierBill.po_id == po.id)
                           .options(selectinload(SupplierBill.lines)).order_by(SupplierBill.id)))


def _sums(db: Session, tenant_id: int, q, line_col, ids: list[int]) -> dict[int, tuple[Decimal, Decimal]]:
    rows = db.execute(q.where(line_col.in_(ids)).group_by(line_col)).all()
    return {i: (Decimal(str(qty)), Decimal(str(value))) for i, qty, value in rows}


def grni_open(db: Session, tenant_id: int, po_line_ids: list[int]) -> dict[int, tuple[Decimal, Decimal]]:
    """Per PO line: the quantity and value received through GRNI (posted receipts not payable at receipt) and not yet
    cleared by a posted bill or by the not-yet-billed part of a posted return to vendor (roadmap 1.9). Their total is the
    GRNI account's balance."""
    got = _sums(db, tenant_id, select(GoodsReceiptLine.po_line_id, func.sum(GoodsReceiptLine.qty), func.sum(GoodsReceiptLine.value))
                .join(GoodsReceipt, and_(GoodsReceipt.tenant_id == GoodsReceiptLine.tenant_id,
                                         GoodsReceipt.id == GoodsReceiptLine.receipt_id))
                .where(GoodsReceiptLine.tenant_id == tenant_id, GoodsReceipt.status == "posted",
                       GoodsReceipt.payable_at_receipt.is_(False)), GoodsReceiptLine.po_line_id, po_line_ids)
    cleared = _sums(db, tenant_id, select(SupplierBillLine.po_line_id, func.sum(SupplierBillLine.qty),
                                          func.sum(SupplierBillLine.grni_value))
                    .join(SupplierBill, and_(SupplierBill.tenant_id == SupplierBillLine.tenant_id,
                                             SupplierBill.id == SupplierBillLine.bill_id))
                    .where(SupplierBillLine.tenant_id == tenant_id, SupplierBill.status == "posted"),
                    SupplierBillLine.po_line_id, po_line_ids)
    sent = _sums(db, tenant_id, select(VendorReturnLine.po_line_id, func.sum(VendorReturnLine.unbilled_qty),
                                       func.sum(VendorReturnLine.grni_value))
                 .join(VendorReturn, and_(VendorReturn.tenant_id == VendorReturnLine.tenant_id,
                                          VendorReturn.id == VendorReturnLine.return_id))
                 .where(VendorReturnLine.tenant_id == tenant_id, VendorReturn.status == "posted"),
                 VendorReturnLine.po_line_id, po_line_ids)
    zero = (Decimal("0"), Decimal("0"))
    return {i: tuple(got.get(i, zero)[k] - cleared.get(i, zero)[k] - sent.get(i, zero)[k] for k in (0, 1))
            for i in po_line_ids}


def _post_bill(db: Session, ctx: Ctx, po: PurchaseOrder, bill: SupplierBill, day: date) -> None:
    """Posts a bill dated day: Dr GRNI at the received value being billed (per line, its share of what is open in GRNI;
    the bill that takes a line's last open quantity clears all of it), Cr AP at the bill amount, the difference to
    Purchase Price Variance. The supplier may then be paid the bill."""
    open_ = grni_open(db, ctx.tenant_id, [ln.po_line_id for ln in bill.lines])
    for ln in bill.lines:
        qty, value = open_[ln.po_line_id]
        ln.grni_value = value if ln.qty >= qty else (value * ln.qty / qty).quantize(CENT)
    cleared = sum((ln.grni_value for ln in bill.lines), Decimal("0"))
    variance = bill.net_total - cleared                 # net amounts only: GST is input credit, never variance
    lines = [(GRNI, cleared, 0), (AP, 0, bill.value)]
    lines.append((PPV, variance, 0) if variance > 0 else (PPV, 0, -variance))
    lines += [(code, sum((getattr(ln, part) or Decimal("0") for ln in bill.lines), Decimal("0")), 0)
              for code, part in INPUT_TAX]            # post_journal skips the zeros
    entry = finance.post_journal(db, ctx.tenant_id, "SUPPLIER_BILL", po.id,
                                 f"Supplier bill {bill.number} ({bill.vendor_ref}) for {po.number}", lines,
                                 entry_date=day, user_id=ctx.user_id)
    bill.status, bill.entry_id, bill.entry_date, bill.variance = "posted", entry.id, day, variance
    po.billed += bill.value


def create_bill(db: Session, ctx: Ctx, po_id: int, vendor_ref: str, bill_date: date, due_date: date | None,
                lines: list[dict], posting_date: date | None = None) -> SupplierBill:
    """A supplier's invoice against the PO's received lines. Each line takes at most its line's received, unbilled
    quantity (409 otherwise: never held). If every line's unit price is within the company's limits of the PO price
    (percentage and line amount), the bill posts at once; otherwise the whole bill is held for approval, its quantities
    taken meanwhile. One live bill per supplier invoice number (compared by invoice_key)."""
    po = get_po(db, ctx, po_id)
    key = invoice_key(vendor_ref)
    if not key:
        raise DomainError(422, "A supplier invoice number needs a letter or a digit")
    today = finance.today(db, ctx.tenant_id)
    if bill_date > today:
        raise DomainError(422, "The bill date cannot be in the future", {"today": today.isoformat()})
    if due_date is not None and due_date < bill_date:
        raise DomainError(422, "The due date cannot be before the bill date")
    by_id = _billable(po, lines)
    partners.lock_partner(db, ctx.tenant_id, po.vendor_id)   # one live bill per invoice number, per supplier
    dup = db.scalar(select(SupplierBill).where(SupplierBill.tenant_id == ctx.tenant_id,
                                               SupplierBill.vendor_id == po.vendor_id, SupplierBill.vendor_ref_key == key,
                                               SupplierBill.status.in_(("held", "posted"))))
    if dup:
        raise DomainError(409, "This supplier bill is already recorded", {"bill_id": dup.id, "number": dup.number})
    priced = _priced(db, ctx, po, by_id, lines)
    bill_lines, total = priced["lines"], priced["total"]
    held = priced["held"]
    day = None if held else finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    for r in lines:
        by_id[r["line_id"]].billed_qty += r["qty"]
    terms = partners.get_partner(db, po.vendor_id).payment_terms_days
    bill = SupplierBill(tenant_id=ctx.tenant_id, number=next_number(db, ctx.tenant_id, "BILL"), po_id=po.id,
                        vendor_id=po.vendor_id, vendor_ref=vendor_ref, vendor_ref_key=key, bill_date=bill_date,
                        due_date=due_date or bill_date + timedelta(days=terms), status="held", value=total,
                        net_total=priced["net"], tax_total=priced["tax"], supply=priced["supply"],
                        created_by=ctx.user_id, lines=bill_lines)
    db.add(bill)
    db.flush()
    if day:
        _post_bill(db, ctx, po, bill, day)
    audit(db, ctx, "purchase_order", po.id, "bill", {
        "bill_id": bill.id, "number": bill.number, "vendor_ref": vendor_ref, "value": str(total), "status": bill.status,
        **({"posting_date": day.isoformat(), "variance": str(bill.variance)} if day else
           {"held_for": {str(bl.po_line_id): bl.held_for.split(",") for bl in bill_lines if bl.held_for}})})
    return bill


def _billable(po: PurchaseOrder, lines: list[dict]) -> dict:
    """{line id: PO line}; 422 for a line not on the PO or listed twice, 409 beyond its received, unbilled quantity
    (received less returned to the vendor, less billed and not taken off by debit notes: roadmap 1.9)."""
    by_id, seen = {ln.id: ln for ln in po.lines}, set()
    for r in lines:
        if r["line_id"] not in by_id:
            raise DomainError(422, f"Line {r['line_id']} is not on this PO")
        if r["line_id"] in seen:
            raise DomainError(422, "A PO line can be billed only once per bill", {"line_id": r["line_id"]})
        seen.add(r["line_id"])
    for r in lines:
        ln = by_id[r["line_id"]]
        billable = ln.received_qty - ln.returned_qty - (ln.billed_qty - ln.debited_qty)
        if r["qty"] > billable:
            raise DomainError(409, NOT_BILLABLE, {"line_id": ln.id, "billable": str(billable.quantize(Q4))})
    return by_id


def _priced(db: Session, ctx: Ctx, po: PurchaseOrder, by_id: dict, lines: list[dict]) -> dict:
    """The bill's lines as they would be: each line's net value, the price limits it breaks (held_for) and its GST
    (roadmap 1.4): the rate on the supplier's invoice (default the item's; 0 for a supplier without a GSTIN, which
    charges none: 422 for another rate), the item's HSN code, CGST + SGST or IGST from the supplier's state against the
    company's (app.core.gst.line_tax). Amounts are sums of the lines'. 409 while the company has no GSTIN."""
    company = identity.tenant_settings(db, ctx.tenant_id)
    if not company.gstin:
        raise DomainError(409, GSTIN_MISSING, {"code": "gstin_missing"})
    supplier = partners.get_partner(db, po.vendor_id)
    registered = supplier.gstin is not None
    # an unregistered supplier from before 1.4 may have no state: it charges no tax, so the company's state serves
    supplier_state = supplier.state_code or company.gst_state_code
    items = catalog.items_by_ids(db, ctx.tenant_id, [by_id[r["line_id"]].item_id for r in lines])
    limits = identity.tenant_settings(db, ctx.tenant_id)
    out, taxes = [], []
    for r in lines:
        ln = by_id[r["line_id"]]
        item = items[ln.item_id]
        rate = r.get("gst_rate")
        if rate is None:
            rate = item.gst_rate if registered else Decimal("0")
        elif rate != 0 and not registered:
            raise DomainError(422, UNREGISTERED, {"line_id": ln.id})
        t = gst.line_tax(r["qty"], r["unit_price"], rate, supplier_state, company.gst_state_code)
        diff = abs(r["unit_price"] - ln.unit_price)
        held = [name for name, over in (("price_pct", diff * 100 > ln.unit_price * limits.bill_price_tolerance_pct),
                                        ("price_amount", diff * r["qty"] > limits.bill_price_tolerance_amount)) if over]
        out.append(SupplierBillLine(po_line_id=ln.id, item_id=ln.item_id, qty=r["qty"].quantize(Q4),
                                    unit_price=r["unit_price"].quantize(CENT), value=t.taxable,
                                    held_for=",".join(held) or None, hsn_code=item.hsn_code, gst_rate=rate,
                                    cgst=t.cgst, sgst=t.sgst, igst=t.igst))
        taxes.append(t)
    amounts = gst.totals(taxes)
    if amounts["total"] > MAX_DOC_TOTAL:
        raise DomainError(422, "Bill total is too large")
    return {"lines": out, "net": amounts["net"], "tax": amounts["tax"], "total": amounts["total"],
            "supply": gst.supply(supplier_state, company.gst_state_code) if registered else None,
            "held": any(bl.held_for for bl in out)}


def bills_by_entries(db: Session, tenant_id: int, entry_ids) -> dict[int, SupplierBill]:
    """{entry id: bill} of the company's bills posted by those journal entries, lines loaded (reports)."""
    ids = list(entry_ids)
    if not ids:
        return {}
    return {b.entry_id: b for b in db.scalars(select(SupplierBill).where(SupplierBill.tenant_id == tenant_id,
                                                                         SupplierBill.entry_id.in_(ids))
                                              .options(selectinload(SupplierBill.lines)))}


def debit_notes_by_entries(db: Session, tenant_id: int, entry_ids) -> dict[int, SupplierDebitNote]:
    """{entry id: debit note} of the company's supplier debit notes posted by those journal entries, lines loaded (the
    GST summary, roadmap 1.9)."""
    ids = list(entry_ids)
    if not ids:
        return {}
    return {n.entry_id: n for n in db.scalars(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == tenant_id,
                                                                              SupplierDebitNote.entry_id.in_(ids))
                                              .options(selectinload(SupplierDebitNote.lines)))}


def preview_bill(db: Session, ctx: Ctx, po_id: int, lines: list[dict]) -> dict:
    """The bill these lines would make (roadmap 1.4), checked as create_bill checks them, writing nothing and locking
    nothing: so the person can match the supplier's printed total before saving."""
    po = get_po(db, ctx, po_id, lock=False)
    return _priced(db, ctx, po, _billable(po, lines), lines)


def _locked_bill(db: Session, ctx: Ctx, po: PurchaseOrder, bill_id: int) -> SupplierBill:
    """The PO's bill, locked FOR UPDATE (fresh), after its PO; 404 for another PO's or an unknown bill."""
    bill = db.scalar(select(SupplierBill).where(SupplierBill.tenant_id == ctx.tenant_id, SupplierBill.id == bill_id,
                                                SupplierBill.po_id == po.id)
                     .with_for_update().execution_options(populate_existing=True))
    if bill is None:
        raise DomainError(404, "Bill not found")
    return bill


def approve_bill(db: Session, ctx: Ctx, po_id: int, bill_id: int, posting_date: date | None = None) -> SupplierBill:
    """A held bill, approved (purchase.approve; never one's own unless admin), posts as a matched bill would, the
    whole price difference to Purchase Price Variance, dated like any posting."""
    po = get_po(db, ctx, po_id)
    bill = _locked_bill(db, ctx, po, bill_id)
    if bill.status != "held":
        raise DomainError(409, f"Only a held bill can be approved (this one is {bill.status})")
    if bill.created_by == ctx.user_id and not identity.allowed(ctx.role, "*"):
        raise DomainError(403, "You cannot approve your own bill")   # segregation of duties
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    bill.approved_by = ctx.user_id
    _post_bill(db, ctx, po, bill, day)
    audit(db, ctx, "purchase_order", po.id, "approve_bill", {"bill_id": bill.id, "number": bill.number,
          "value": str(bill.value), "variance": str(bill.variance), "posting_date": day.isoformat()})
    return bill


def reject_bill(db: Session, ctx: Ctx, po_id: int, bill_id: int, reason: str) -> SupplierBill:
    """A held bill declined (purchase.approve): it posts nothing, its quantities can be billed again and the supplier's
    invoice number is free for a corrected bill. The reason is kept in the audit log."""
    po = get_po(db, ctx, po_id)
    bill = _locked_bill(db, ctx, po, bill_id)
    if bill.status != "held":
        raise DomainError(409, f"Only a held bill can be rejected (this one is {bill.status})")
    by_id = {ln.id: ln for ln in po.lines}
    for ln in bill.lines:
        by_id[ln.po_line_id].billed_qty -= ln.qty
    bill.status = "rejected"
    audit(db, ctx, "purchase_order", po.id, "reject_bill", {"bill_id": bill.id, "number": bill.number, "reason": reason})
    return bill


def reverse_bill(db: Session, ctx: Ctx, po_id: int, bill_id: int, reason: str,
                 posting_date: date | None = None) -> SupplierBill:
    """Undoes a posted bill with the exact opposite entry (Dr AP, Cr GRNI, the variance back): its quantities can be
    billed again and the supplier's invoice number is free. posting.reverse; neither who entered nor who approved it
    reverses it, unless an admin. 409 if the PO would then be paid more than it owes (its payments go first), or once a
    debit note took something off it (roadmap 1.9: debit notes stand)."""
    po = get_po(db, ctx, po_id)
    bill = _locked_bill(db, ctx, po, bill_id)
    if bill.status == "reversed":
        raise DomainError(409, "Already reversed")
    if bill.status != "posted":
        raise DomainError(409, f"Only a posted bill can be reversed (this one is {bill.status})")
    identity.ensure_may_reverse(ctx, {bill.created_by} | ({bill.approved_by} if bill.approved_by else set()))
    if any(ln.debited_qty > 0 for ln in bill.lines):
        raise DomainError(409, "This bill has debit notes: it stands", {"bill_id": bill.id, "number": bill.number})
    payable_after = po.billed - bill.value
    if payable_after < po.paid + po.debited:
        raise DomainError(409, "Reverse the supplier payments first",
                          {"paid": str(po.paid.quantize(CENT)), "payable_after": str(payable_after.quantize(CENT))})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(po.id))
    finance.reverse_entry(db, ctx, bill.entry_id, f"Reversal of supplier bill {bill.number} ({bill.vendor_ref})",
                          entry_date=day)
    by_id = {ln.id: ln for ln in po.lines}
    for ln in bill.lines:
        by_id[ln.po_line_id].billed_qty -= ln.qty
    po.billed -= bill.value
    bill.status = "reversed"
    audit(db, ctx, "purchase_order", po.id, "reverse_bill", {"bill_id": bill.id, "number": bill.number, "reason": reason,
          "value": str(bill.value), "posting_date": day.isoformat()})
    return bill


def grni_report(db: Session, tenant_id: int) -> dict:
    """Goods received and not yet billed (by a posted bill), per vendor, PO and line: quantity and value open in GRNI.
    Its total is the GRNI account's balance, returned with it (account_balance, what is owed: credit minus debit)."""
    ids = set(db.scalars(select(GoodsReceiptLine.po_line_id).join(GoodsReceipt, and_(
        GoodsReceipt.tenant_id == GoodsReceiptLine.tenant_id, GoodsReceipt.id == GoodsReceiptLine.receipt_id))
        .where(GoodsReceiptLine.tenant_id == tenant_id, GoodsReceipt.status == "posted",
               GoodsReceipt.payable_at_receipt.is_(False))))
    ids |= set(db.scalars(select(SupplierBillLine.po_line_id).join(SupplierBill, and_(
        SupplierBill.tenant_id == SupplierBillLine.tenant_id, SupplierBill.id == SupplierBillLine.bill_id))
        .where(SupplierBillLine.tenant_id == tenant_id, SupplierBill.status == "posted")))
    open_ = grni_open(db, tenant_id, sorted(ids))
    vendors = {p.id: p.name for p in partners.list_partners(db, tenant_id, "vendor")}
    rows = []
    for line_id, item_id, po_id, number, vendor_id in db.execute(
            select(POLine.id, POLine.item_id, PurchaseOrder.id, PurchaseOrder.number, PurchaseOrder.vendor_id)
            .join(PurchaseOrder, and_(PurchaseOrder.tenant_id == POLine.tenant_id, PurchaseOrder.id == POLine.po_id))
            .where(POLine.tenant_id == tenant_id, POLine.id.in_(sorted(ids)))):
        qty, value = open_[line_id]
        if qty or value:
            rows.append({"vendor_id": vendor_id, "vendor": vendors.get(vendor_id), "po_id": po_id, "po_number": number,
                         "po_line_id": line_id, "item_id": item_id, "qty": qty.quantize(Q4), "value": value.quantize(CENT)})
    rows.sort(key=lambda r: (r["vendor"] or "", r["vendor_id"], r["po_id"], r["po_line_id"]))
    balance = next((r["balance"] for r in finance.trial_balance(db, tenant_id) if r["code"] == GRNI), 0)
    return {"lines": rows, "total": sum((r["value"] for r in rows), Decimal("0")).quantize(CENT),
            "account_balance": (-Decimal(str(balance))).quantize(CENT) + 0}


def payables(db: Session, tenant_id: int) -> dict:
    """What is owed to suppliers, per document: posted bills, and on a PO with receipts from before bills, what they
    still owe ("received_before_bills", dated by its first receipt, due that plus the supplier's payment terms). A
    PO's payments are recorded against the PO, so they are applied to its documents oldest due first (choosing the
    bill: roadmap 1.10), after what its debit notes (1.9) took off what was owed, each on the bills it was raised
    against (debited). Each open document with its date, due date, days overdue as of the company's today, amount,
    debited, paid and open; most overdue first. Their total is the payables account's balance (credit less debit)."""
    orders = db.scalars(select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant_id,
                                                    PurchaseOrder.billed > PurchaseOrder.paid + PurchaseOrder.debited)
                        .order_by(PurchaseOrder.id)).all()
    debited: dict[int, Decimal] = {}
    for note in db.scalars(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == tenant_id,
                                                           SupplierDebitNote.po_id.in_([po.id for po in orders]))
                           .options(selectinload(SupplierDebitNote.lines)).order_by(SupplierDebitNote.id)):
        left = note.ap_amount                      # what it took off what was owed, on its lines' bills in turn
        for ln in note.lines:
            take = min(left, ln.value + ln.cgst + ln.sgst + ln.igst)
            debited[ln.bill_id] = debited.get(ln.bill_id, Decimal("0")) + take
            left -= take
    by_po: dict[int, list[SupplierBill]] = {}
    for b in db.scalars(select(SupplierBill).where(SupplierBill.tenant_id == tenant_id, SupplierBill.status == "posted",
                                                   SupplierBill.po_id.in_([po.id for po in orders]))
                        .order_by(SupplierBill.id)):
        by_po.setdefault(b.po_id, []).append(b)
    legacy = {po.id: po.billed - sum((b.value for b in by_po.get(po.id, [])), Decimal("0")) for po in orders}
    received_on = finance.first_posting_dates(db, tenant_id, "PO_RECEIPT", [i for i, v in legacy.items() if v > 0])
    vendors = {p.id: p for p in partners.list_partners(db, tenant_id, "vendor")}
    today = finance.today(db, tenant_id)
    rows = []
    for po in orders:
        vendor = vendors.get(po.vendor_id)
        docs = [{"kind": "bill", "bill_id": b.id, "number": b.number, "vendor_ref": b.vendor_ref, "date": b.bill_date,
                 "due_date": b.due_date, "amount": b.value, "debited": debited.get(b.id, Decimal("0"))}
                for b in by_po.get(po.id, [])]
        if legacy[po.id] > 0:
            day = received_on.get(po.id)
            docs.append({"kind": "received_before_bills", "bill_id": None, "number": None, "vendor_ref": None,
                         "date": day, "amount": legacy[po.id], "debited": Decimal("0"),
                         "due_date": day + timedelta(days=vendor.payment_terms_days if vendor else 30) if day else None})
        docs.sort(key=lambda d: (d["due_date"] or date.max, d["date"] or date.max, d["bill_id"] or 0))
        left = po.paid
        for d in docs:
            owed = d["amount"] - d["debited"]
            applied = min(left, owed)
            left -= applied
            if owed - applied > 0:
                rows.append({"vendor_id": po.vendor_id, "vendor": vendor.name if vendor else None, "po_id": po.id,
                             "po_number": po.number, **d,
                             "days_overdue": max((today - d["due_date"]).days, 0) if d["due_date"] else 0,
                             "amount": d["amount"].quantize(CENT), "debited": d["debited"].quantize(CENT),
                             "paid": applied.quantize(CENT), "open": (owed - applied).quantize(CENT)})
    rows.sort(key=lambda r: (r["due_date"] or date.max, r["po_number"], r["number"] or ""))
    order = ["vendor_id", "vendor", "po_id", "po_number", "kind", "bill_id", "number", "vendor_ref", "date", "due_date",
             "days_overdue", "amount", "debited", "paid", "open"]
    return {"lines": [{k: r[k] for k in order} for r in rows],
            "total": sum((r["open"] for r in rows), Decimal("0")).quantize(CENT),
            "account_balance": -finance.account_balance(db, tenant_id, AP) + 0}


def list_bills(db: Session, tenant_id: int, status: str | None, limit: int, offset: int) -> list[dict]:
    """The company's supplier bills of every PO, newest first (one status or all), each with its PO's number and
    vendor's name: the approvers' queue is status "held"."""
    q = select(SupplierBill, PurchaseOrder.number).join(PurchaseOrder, and_(
        PurchaseOrder.tenant_id == SupplierBill.tenant_id, PurchaseOrder.id == SupplierBill.po_id)).where(
        SupplierBill.tenant_id == tenant_id)
    if status:
        q = q.where(SupplierBill.status == status)
    rows = db.execute(q.options(selectinload(SupplierBill.lines)).order_by(SupplierBill.id.desc())
                      .limit(limit).offset(offset)).all()
    vendors = {p.id: p.name for p in partners.list_partners(db, tenant_id, "vendor")}
    return [{"bill": b, "po_number": number, "vendor": vendors.get(b.vendor_id)} for b, number in rows]
