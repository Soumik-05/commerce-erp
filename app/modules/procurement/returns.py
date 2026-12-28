"""Returns to vendor and supplier debit notes (roadmap 1.9): goods sent back to the supplier against a PO's goods
receipt lines, and what that takes off what the supplier is owed.

A return takes the quantity out of one warehouse of the company (the receipts' own by default; any, a non-sellable
quarantine included) at that warehouse's moving-average cost (inventory.issue: only available stock, never reserved;
409 when short). Each line's quantity is first the PO line's part not yet billed, then its billed part:
- not yet billed: Dr 2200 GRNI at the receipt price (the PO line's share of what is open in GRNI; the return that clears
  its open quantity takes what is left of its value) / Cr 1200 at cost, the difference to 5100 (VENDOR_RETURN, ref the
  PO); what may still be billed drops by it;
- billed: the return's debit note, DN-26-27-000001, raised in the same transaction, against the PO's posted bill
  lines, newest bill first: the bill price and the input GST in proportion (the note completing a bill line takes what
  is left of it) come off each bill's balance in full (roadmap 1.10); where a bill has less open than that, what its
  payments paid is first taken back to their advances (newest allocation first), as a credit note does on a paid
  invoice: Dr 2000 the part that was open, Dr 1500 Supplier Advances the part taken back / Cr 1200 at cost / Cr
  1401-1403 the GST in the bill's own split, the difference to 5100 (DEBIT_NOTE, ref the PO). After 30 November following the bill's financial year (CGST Act section 34(2)) a line is
  value-only: it takes the net amount off and reverses no GST, and the note says so.

A return without a debit note is reversed whole, once (posting.reverse, never one's own unless admin); a debit note
stands, so neither its return nor its bills are reversed. Receipts posted before supplier bills (payable at receipt)
are not returned against.

Locks, one order for every path: the PO, its posted bills (by id), the balances of the bills the note takes from (by
id), the payments allocated to them (by id), the finance settings (posting_date), the stock rows in one sorted pass,
the number counters last."""
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, selectinload

from app.core import gst
from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import fy_short, next_number
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory
from app.modules.partners import service as partners

from . import payments as supplier_payments
from . import service as procurement
from .models import (GoodsReceipt, GoodsReceiptLine, PurchaseOrder, SupplierBill, SupplierBillLine, SupplierDebitNote,
                     SupplierDebitNoteLine, VendorReturn, VendorReturnLine)

ZERO, Q4 = Decimal("0.00"), Decimal("0.0001")
GRNI, AP, PPV, INVENTORY, ADVANCES = "2200", "2000", "5100", "1200", "1500"
PARTS = ("cgst", "sgst", "igst")
INPUT = {"cgst": "1401", "sgst": "1402", "igst": "1403"}
RETURN_STATUSES = ("posted", "reversed")
TOO_MUCH = "Return exceeds what this receipt line received less earlier returns"
BEFORE_BILLS = "This receipt was posted before supplier bills: reverse it or correct it by hand"
ON_HELD_BILL = "Part of this quantity is on a held bill: approve or reject it first"
VALUE_ONLY = ("Input GST is not reversed on value-only lines: their bill's last day for a GST credit note (30 November "
              "after its financial year, CGST Act section 34(2)) has passed, so this debit note takes only their net "
              "amount off what is owed")


def returned(db: Session, tenant_id: int, receipt_line_ids) -> dict[int, Decimal]:
    """{goods receipt line id: quantity its posted returns sent back}."""
    ids = list(receipt_line_ids)
    if not ids:
        return {}
    rows = db.execute(select(VendorReturnLine.receipt_line_id, func.sum(VendorReturnLine.qty))
                      .join(VendorReturn, and_(VendorReturn.tenant_id == VendorReturnLine.tenant_id,
                                               VendorReturn.id == VendorReturnLine.return_id))
                      .where(VendorReturnLine.tenant_id == tenant_id, VendorReturnLine.receipt_line_id.in_(ids),
                             VendorReturn.status == "posted")
                      .group_by(VendorReturnLine.receipt_line_id)).all()
    return {i: Decimal(q) for i, q in rows}


def receipts(db: Session, tenant_id: int, po_id: int) -> tuple[list, dict[int, Decimal]]:
    """The PO's goods receipts (oldest first), and {receipt line id: quantity sent back} of their lines."""
    found = procurement.receipts(db, tenant_id, po_id)
    return found, returned(db, tenant_id, [ln.id for g in found for ln in g.lines])


def _debited(db: Session, tenant_id: int, bill_line_ids) -> dict[int, dict[str, Decimal]]:
    """{bill line id: {value, cgst, sgst, igst}} its debit notes took off it so far."""
    ids = list(bill_line_ids)
    if not ids:
        return {}
    rows = db.execute(select(SupplierDebitNoteLine.bill_line_id, func.sum(SupplierDebitNoteLine.value),
                             *(func.sum(getattr(SupplierDebitNoteLine, p)) for p in PARTS))
                      .where(SupplierDebitNoteLine.tenant_id == tenant_id, SupplierDebitNoteLine.bill_line_id.in_(ids))
                      .group_by(SupplierDebitNoteLine.bill_line_id)).all()
    return {r[0]: dict(zip(("value", *PARTS), (Decimal(x) for x in r[1:]))) for r in rows}


def _receipt_lines(db: Session, ctx: Ctx, po: PurchaseOrder, ids: list[int]) -> dict[int, tuple[GoodsReceiptLine, GoodsReceipt]]:
    rows = db.execute(select(GoodsReceiptLine, GoodsReceipt).join(GoodsReceipt, and_(
        GoodsReceipt.tenant_id == GoodsReceiptLine.tenant_id, GoodsReceipt.id == GoodsReceiptLine.receipt_id))
        .where(GoodsReceiptLine.tenant_id == ctx.tenant_id, GoodsReceiptLine.id.in_(ids), GoodsReceipt.po_id == po.id)
        .execution_options(populate_existing=True)).all()
    return {rl.id: (rl, g) for rl, g in rows}


def create_return(db: Session, ctx: Ctx, po_id: int, lines: list[dict], reason: str, warehouse_id: int | None = None,
                  posting_date: date | None = None) -> tuple[VendorReturn, SupplierDebitNote | None, PurchaseOrder]:
    """Sends back these quantities of the PO's goods receipt lines ([{receipt_line_id, qty}]) from warehouse_id (default
    the receipts' own), dated posting_date (default the company's today; on or after the PO's last posting): the return,
    its debit note (None when nothing returned was billed) and the PO. 422 a line not on the PO's receipts or listed
    twice, or receipts at several warehouses without warehouse_id; 404 another company's warehouse; 409 a reversed
    receipt or one from before bills, a line beyond what it received less its earlier returns, billed quantity still on a
    held bill, or stock not available there."""
    po = procurement.get_po(db, ctx, po_id)
    ids = [r["receipt_line_id"] for r in lines]
    if len(set(ids)) != len(ids):
        dup = next(i for i in ids if ids.count(i) > 1)
        raise DomainError(422, f"Receipt line {dup} is listed twice")
    found = _receipt_lines(db, ctx, po, ids)
    for i in ids:
        if i not in found:
            raise DomainError(422, f"Receipt line {i} is not on this PO")
    for rl, g in found.values():
        if g.status != "posted":
            raise DomainError(409, "This receipt is reversed", {"receipt": g.number})
        if g.payable_at_receipt:
            raise DomainError(409, BEFORE_BILLS, {"receipt": g.number})
    before = returned(db, ctx.tenant_id, ids)
    for r in lines:
        rl, _ = found[r["receipt_line_id"]]
        earlier = before.get(rl.id, ZERO)
        if earlier + r["qty"] > rl.qty:
            raise DomainError(409, TOO_MUCH, {"receipt_line_id": rl.id, "received": str(rl.qty.quantize(Q4)),
                                              "returned": str(earlier.quantize(Q4)),
                                              "returnable": str((rl.qty - earlier).quantize(Q4))})
    if warehouse_id is None:
        homes = {g.warehouse_id for _, g in found.values()}
        if len(homes) > 1:
            raise DomainError(422, "These receipts were received at different warehouses: name the warehouse the goods "
                                   "leave from")
        wh_id = homes.pop()
    else:
        wh_id = warehouse_id
    inventory.ensure_warehouse(db, ctx.tenant_id, wh_id)

    # what of each line is not billed yet (first), and which posted bill lines the rest comes off (newest bill first)
    po_lines = {ln.id: ln for ln in po.lines}
    unbilled_left = {i: ln.received_qty - ln.returned_qty - (ln.billed_qty - ln.debited_qty) for i, ln in po_lines.items()}
    split, wanted = {}, {}
    for r in sorted(lines, key=lambda r: r["receipt_line_id"]):
        rl, _ = found[r["receipt_line_id"]]
        u = min(r["qty"], max(unbilled_left[rl.po_line_id], ZERO))
        unbilled_left[rl.po_line_id] -= u
        split[rl.id] = u
        if r["qty"] > u:
            wanted[rl.id] = r["qty"] - u
    bills = []
    if wanted:
        bills = list(db.scalars(select(SupplierBill).where(SupplierBill.tenant_id == ctx.tenant_id,
                                                           SupplierBill.po_id == po.id, SupplierBill.status == "posted")
                                .options(selectinload(SupplierBill.lines)).order_by(SupplierBill.id)
                                .with_for_update().execution_options(populate_existing=True)))
    takes: dict[int, list[tuple[SupplierBill, SupplierBillLine, Decimal]]] = {}
    room = {bl.id: bl.qty - bl.debited_qty for b in bills for bl in b.lines}
    for rl_id, need in sorted(wanted.items()):
        rl, _ = found[rl_id]
        for b in sorted(bills, key=lambda b: (b.entry_date, b.id), reverse=True):
            for bl in b.lines:
                if bl.po_line_id == rl.po_line_id and need > 0 and room[bl.id] > 0:
                    take = min(need, room[bl.id])
                    room[bl.id] -= take
                    need -= take
                    takes.setdefault(rl_id, []).append((b, bl, take))
        if need > 0:
            raise DomainError(409, ON_HELD_BILL, {"receipt_line_id": rl_id, "po_line_id": rl.po_line_id,
                                                  "on_held_bills": str(need.quantize(Q4))})
    noted = sorted({b.id for pieces in takes.values() for b, _, _ in pieces})
    bals = {x.bill_id: x for x in supplier_payments.lock_balances(db, ctx.tenant_id, [
        x.id for x in supplier_payments.bill_balances(db, ctx.tenant_id, noted).values()]).values()}
    paying = supplier_payments.payments_paying(db, ctx, [x.id for x in bals.values()])

    day = finance.posting_date(db, ctx.tenant_id, posting_date, procurement.postings_of(db, ctx.tenant_id, po.id))
    inventory.lock_balances(db, ctx.tenant_id, issues=[(found[i][0].item_id, wh_id) for i in ids])
    open_ = procurement.grni_open(db, ctx.tenant_id, sorted({found[i][0].po_line_id for i in ids}))
    debited_before = _debited(db, ctx.tenant_id, [bl.id for b in bills for bl in b.lines])
    rows, note_lines = [], []
    for r in sorted(lines, key=lambda r: (found[r["receipt_line_id"]][0].item_id, r["receipt_line_id"])):
        rl, _ = found[r["receipt_line_id"]]
        q, u = r["qty"].quantize(Q4), split[rl.id].quantize(Q4)
        moved = inventory.issue(db, ctx, rl.item_id, wh_id, q, "VENDOR_RETURN", po.id, entry_date=day)
        unbilled_cost = moved.value if u == q else gst.round_paisa(moved.value * u / q)
        grni = ZERO
        if u:
            open_q, open_v = open_[rl.po_line_id]
            grni = open_v if u >= open_q else gst.round_paisa(open_v * u / open_q)
            open_[rl.po_line_id] = (open_q - u, open_v - grni)
        line = VendorReturnLine(tenant_id=ctx.tenant_id, receipt_line_id=rl.id, po_line_id=rl.po_line_id,
                                item_id=rl.item_id, qty=q, value=moved.value, unbilled_qty=u, unbilled_value=unbilled_cost,
                                grni_value=grni, ledger_id=moved.ledger_id)
        rows.append(line)
        billed_cost, billed_qty = moved.value - unbilled_cost, q - u
        pieces = takes.get(rl.id, [])
        for k, (b, bl, take) in enumerate(pieces):
            cost = billed_cost - sum((p.cost for p in note_lines if p.return_line is line), ZERO) \
                if k == len(pieces) - 1 else gst.round_paisa(billed_cost * take / billed_qty)
            done = debited_before.setdefault(bl.id, {"value": ZERO, **{p: ZERO for p in PARTS}})
            completes = bl.debited_qty + take == bl.qty
            reverse_gst = bl.gst_rate is not None and day <= gst.credit_note_last_day(b.bill_date)
            amounts = {"value": (bl.value - done["value"]) if completes else gst.round_paisa(bl.value * take / bl.qty)}
            for p in PARTS:
                whole = getattr(bl, p) or ZERO
                amounts[p] = ((whole - done[p]) if completes else gst.round_paisa(whole * take / bl.qty)) \
                    if reverse_gst else ZERO
            for key, v in amounts.items():
                done[key] += v
            bl.debited_qty += take
            dn = SupplierDebitNoteLine(tenant_id=ctx.tenant_id, bill_id=b.id, bill_line_id=bl.id,
                                       po_line_id=bl.po_line_id, item_id=bl.item_id, qty=take.quantize(Q4),
                                       unit_price=bl.unit_price,
                                       cost=cost, gst_rate=bl.gst_rate, supply=b.supply if bl.gst_rate is not None else None,
                                       gst_reversed=reverse_gst, **amounts)
            dn.return_line = line
            note_lines.append(dn)
    value = sum((ln.value for ln in rows), ZERO)
    grni_total = sum((ln.grni_value for ln in rows), ZERO)
    unbilled_cost = sum((ln.unbilled_value for ln in rows), ZERO)
    number = next_number(db, ctx.tenant_id, "RV", fy_short(day), width=6)
    entry_id = None
    if any(ln.unbilled_qty for ln in rows):
        diff = unbilled_cost - grni_total             # stock left at more than the receipt price: Dr 5100
        entry = finance.post_journal(db, ctx.tenant_id, "VENDOR_RETURN", po.id, f"Return to vendor {number} of {po.number}",
                                     [(GRNI, grni_total, 0), (INVENTORY, 0, unbilled_cost),
                                      (PPV, diff, 0) if diff > 0 else (PPV, 0, -diff)], entry_date=day, user_id=ctx.user_id)
        entry_id = entry.id
    ret = VendorReturn(tenant_id=ctx.tenant_id, number=number, po_id=po.id, vendor_id=po.vendor_id, warehouse_id=wh_id,
                       entry_date=day, value=value, grni_value=grni_total, entry_id=entry_id, status="posted",
                       reason=reason, created_by=ctx.user_id, lines=rows)
    db.add(ret)
    for ln in rows:
        po_lines[ln.po_line_id].returned_qty += ln.qty
        po_lines[ln.po_line_id].debited_qty += ln.qty - ln.unbilled_qty
    db.flush()
    note = _raise_note(db, ctx, po, ret, note_lines, day, bals, paying) if note_lines else None
    audit(db, ctx, "purchase_order", po.id, "return_to_vendor", {
        "return_id": ret.id, "number": number, "warehouse_id": wh_id, "reason": reason, "value": str(value),
        "grni_value": str(grni_total), "posting_date": day.isoformat(),
        "lines": [{"receipt_line_id": ln.receipt_line_id, "qty": str(ln.qty), "value": str(ln.value),
                   "unbilled_qty": str(ln.unbilled_qty)} for ln in rows],
        **({"debit_note": note.number, "debit_note_total": str(note.total)} if note else {})})
    return ret, note, po


def _raise_note(db: Session, ctx: Ctx, po: PurchaseOrder, ret: VendorReturn, lines: list[SupplierDebitNoteLine],
                day: date, bals: dict, paying: list) -> SupplierDebitNote:
    """The return's debit note for its billed part, posted: each bill's share (its lines' net and GST) comes off the
    bill's balance; what the bill no longer had open is taken back from its payments to their advances (1500) first.
    bals: {bill id: its balance row, locked}; paying: the payments allocated to them, locked."""
    for ln in lines:
        ln.return_line_id = ln.return_line.id
    totals = {p: sum((getattr(ln, p) for ln in lines), ZERO) for p in ("value", "cost", *PARTS)}
    tax = totals["cgst"] + totals["sgst"] + totals["igst"]
    total = totals["value"] + tax
    share: dict[int, Decimal] = {}
    for ln in lines:
        share[ln.bill_id] = share.get(ln.bill_id, ZERO) + ln.value + ln.cgst + ln.sgst + ln.igst
    back = {i: max(s - supplier_payments.open_of(bals[i]), ZERO) for i, s in share.items()}
    advance = sum(back.values(), ZERO)
    ap = total - advance
    variance = totals["cost"] - totals["value"]        # stock cost above the bill price: Dr 5100
    number = next_number(db, ctx.tenant_id, "DN", fy_short(day), width=6)
    journal = [(AP, ap, 0), (ADVANCES, advance, 0), (INVENTORY, 0, totals["cost"]),
               *((INPUT[p], 0, totals[p]) for p in PARTS),
               (PPV, variance, 0) if variance > 0 else (PPV, 0, -variance)]
    entry = finance.post_journal(db, ctx.tenant_id, "DEBIT_NOTE", po.id, f"Debit note {number} for {ret.number} of {po.number}",
                                 journal, entry_date=day, user_id=ctx.user_id)
    note = SupplierDebitNote(tenant_id=ctx.tenant_id, number=number, po_id=po.id, vendor_id=po.vendor_id, return_id=ret.id,
                             note_date=day, net_total=totals["value"], cgst_total=totals["cgst"],
                             sgst_total=totals["sgst"], igst_total=totals["igst"], tax_total=tax, total=total,
                             cost=totals["cost"], variance=variance, ap_amount=ap, advance_amount=advance,
                             entry_id=entry.id, created_by=ctx.user_id, lines=lines)
    db.add(note)
    for i in sorted(share):
        if back[i]:
            supplier_payments.take_back(ctx, bals[i], back[i], day, {po.id: po}, paying, entry.id)
        bals[i].debited += share[i]
    po.debited += total
    po.advanced += advance
    db.flush()
    return note


def _locked(db: Session, ctx: Ctx, po: PurchaseOrder, return_id: int) -> VendorReturn:
    r = db.scalar(select(VendorReturn).where(VendorReturn.tenant_id == ctx.tenant_id, VendorReturn.id == return_id,
                                             VendorReturn.po_id == po.id)
                  .options(selectinload(VendorReturn.lines)).with_for_update().execution_options(populate_existing=True))
    if r is None:
        raise DomainError(404, "Return not found")
    return r


def note_of(db: Session, tenant_id: int, return_id: int) -> SupplierDebitNote | None:
    return db.scalar(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == tenant_id,
                                                     SupplierDebitNote.return_id == return_id)
                     .options(selectinload(SupplierDebitNote.lines)))


def reverse_return(db: Session, ctx: Ctx, po_id: int, return_id: int, reason: str,
                   posting_date: date | None = None) -> PurchaseOrder:
    """Undoes a return keyed in error (posting.reverse; never one's own unless admin): its stock comes back into the
    warehouse it left at the value it left with, its entry is reversed (GRNI open again), its quantities no longer count
    as returned. 409 "Already reversed"; 409 once it has a debit note (which stands). Lock order: PO, return, finance
    settings, stock rows (inventory.reverse)."""
    po = procurement.get_po(db, ctx, po_id)
    ret = _locked(db, ctx, po, return_id)
    if ret.status != "posted":
        raise DomainError(409, "Already reversed")
    note = note_of(db, ctx.tenant_id, ret.id)
    if note is not None:
        raise DomainError(409, "This return has a debit note: it stands", {"debit_note_id": note.id, "number": note.number})
    identity.ensure_may_reverse(ctx, {ret.created_by})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, procurement.postings_of(db, ctx.tenant_id, po.id))
    inventory.reverse(db, ctx, [ln.ledger_id for ln in ret.lines], entry_date=day)
    finance.reverse_entry(db, ctx, ret.entry_id, f"Reversal of return to vendor {ret.number} of {po.number}",
                          entry_date=day)
    by_id = {ln.id: ln for ln in po.lines}
    for ln in ret.lines:
        by_id[ln.po_line_id].returned_qty -= ln.qty
    ret.status = "reversed"
    db.flush()
    audit(db, ctx, "purchase_order", po.id, "reverse_return_to_vendor", {
        "return_id": ret.id, "number": ret.number, "reason": reason, "value": str(ret.value),
        "posting_date": day.isoformat()})
    return po


def po_returns(db: Session, tenant_id: int, po_id: int) -> list[tuple[VendorReturn, SupplierDebitNote | None]]:
    """The PO's returns, oldest first, each with its debit note; 404 another company's PO."""
    po = procurement.find_po(db, tenant_id, po_id)
    rets = list(db.scalars(select(VendorReturn).where(VendorReturn.tenant_id == tenant_id, VendorReturn.po_id == po.id)
                           .options(selectinload(VendorReturn.lines)).order_by(VendorReturn.id)))
    notes = {n.return_id: n for n in db.scalars(select(SupplierDebitNote).where(
        SupplierDebitNote.tenant_id == tenant_id, SupplierDebitNote.po_id == po.id)
        .options(selectinload(SupplierDebitNote.lines)))}
    return [(r, notes.get(r.id)) for r in rets]


def get_return(db: Session, tenant_id: int, return_id: int) -> tuple[VendorReturn, SupplierDebitNote | None, str]:
    """One return, its debit note and its PO's number; 404 another company's or an unknown one."""
    row = db.execute(select(VendorReturn, PurchaseOrder.number).join(PurchaseOrder, and_(
        PurchaseOrder.tenant_id == VendorReturn.tenant_id, PurchaseOrder.id == VendorReturn.po_id))
        .where(VendorReturn.tenant_id == tenant_id, VendorReturn.id == return_id)
        .options(selectinload(VendorReturn.lines))).first()
    if row is None:
        raise DomainError(404, "Return not found")
    return row[0], note_of(db, tenant_id, return_id), row[1]


def get_note(db: Session, tenant_id: int, note_id: int) -> dict:
    """One debit note, as printed: with its return's and PO's numbers, the supplier and the company (name, GSTIN,
    state) and the bills its lines are against; 404 another company's or an unknown one."""
    note = db.scalar(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == tenant_id,
                                                     SupplierDebitNote.id == note_id)
                     .options(selectinload(SupplierDebitNote.lines)))
    if note is None:
        raise DomainError(404, "Debit note not found")
    return _note_view(db, tenant_id, note)


def _note_view(db: Session, tenant_id: int, note: SupplierDebitNote) -> dict:
    ret = db.get(VendorReturn, note.return_id)
    po = db.get(PurchaseOrder, note.po_id)
    bills = {b.id: b for b in db.scalars(select(SupplierBill).where(
        SupplierBill.tenant_id == tenant_id, SupplierBill.id.in_({ln.bill_id for ln in note.lines})))}
    supplier = partners.get_partner(db, note.vendor_id)
    company = identity.get_tenant(db, tenant_id)
    return {"note": note, "return_number": ret.number, "po_number": po.number, "bills": bills,
            "supplier": {"name": supplier.name, "gstin": supplier.gstin, "state_code": supplier.state_code,
                         "address": supplier.address},
            "company": {"name": company.name, "gstin": company.gstin, "state_code": company.gst_state_code,
                        "address": company.address}}


def list_notes(db: Session, tenant_id: int, limit: int, offset: int) -> list[dict]:
    """The company's debit notes, newest first, as get_note gives them."""
    notes = db.scalars(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == tenant_id)
                       .options(selectinload(SupplierDebitNote.lines))
                       .order_by(SupplierDebitNote.note_date.desc(), SupplierDebitNote.id.desc()).limit(limit).offset(offset))
    return [_note_view(db, tenant_id, n) for n in notes]


def record_supplier_credit(db: Session, ctx: Ctx, note_id: int, ref: str) -> dict:
    """Records the supplier's own credit note number on a debit note, once (the GST document that reduces input tax
    credit, CGST Act section 34). 409 when one is recorded already. Audited."""
    note = db.scalar(select(SupplierDebitNote).where(SupplierDebitNote.tenant_id == ctx.tenant_id,
                                                     SupplierDebitNote.id == note_id)
                     .with_for_update().execution_options(populate_existing=True))
    if note is None:
        raise DomainError(404, "Debit note not found")
    if note.supplier_credit_ref is not None:
        raise DomainError(409, "The supplier's credit note is already recorded",
                          {"supplier_credit_ref": note.supplier_credit_ref})
    note.supplier_credit_ref = ref
    db.flush()
    audit(db, ctx, "purchase_order", note.po_id, "supplier_credit_note", {"debit_note": note.number, "ref": ref})
    return get_note(db, ctx.tenant_id, note.id)
