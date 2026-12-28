import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core import gst
from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import fy_label, fy_short, next_number
from app.core.types import MAX_DOC_TOTAL
from app.modules.catalog import service as catalog
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory
from app.modules.partners import service as partners

from . import receipts
from .models import CreditNote, Invoice, InvoiceBalance, InvoiceLine, SalesOrder, Shipment, ShipmentLine, SOLine

CENT, Q4 = Decimal("0.01"), Decimal("0.0001")
log = logging.getLogger("erp.sales")


GSTIN_MISSING = "Set the company's GSTIN in company settings first"


def create_so(db: Session, ctx: Ctx, customer_id: int, warehouse_id: int, lines: list[dict],
              place_of_supply: str | None = None):
    """A draft order. GST (roadmap 1.4) is computed per line now and frozen: each item's rate and HSN code as they
    are, the company's state against the place of supply (place_of_supply: the ship-to state, default the customer's
    state) giving CGST + SGST or IGST (app.core.gst.line_tax); the order's amounts are the sums of its lines'. 409 when
    the company has no GSTIN yet or the warehouse's stock is not for sale (roadmap 1.7); 422 without a place of supply."""
    cust, wh = partners.get_partner(db, customer_id), inventory.get_warehouse(db, warehouse_id)
    if not cust or cust.tenant_id != ctx.tenant_id or cust.kind != "customer":
        raise DomainError(404, "Customer not found")
    if not wh or wh.tenant_id != ctx.tenant_id:
        raise DomainError(404, "Warehouse not found")
    if not wh.sellable:
        raise DomainError(409, inventory.NOT_FOR_SALE, {"warehouse_id": wh.id})
    catalog.ensure_items(db, ctx.tenant_id, [l["item_id"] for l in lines])
    if any(l["unit_price"] <= 0 for l in lines) and not identity.allowed(ctx.role, "*"):
        raise DomainError(422, "Zero-price lines need an admin")  # basic price control
    company = identity.tenant_settings(db, ctx.tenant_id)
    if not company.gstin:
        raise DomainError(409, GSTIN_MISSING, {"code": "gstin_missing"})
    pos = place_of_supply or cust.state_code
    if pos is None:
        raise DomainError(422, "A place of supply is needed: set the customer's GST state, or give place_of_supply")
    if not gst.valid_state(pos):
        raise DomainError(422, f"Not a GST state code: {pos}")
    raw_total = sum((l["qty"] * l["unit_price"] for l in lines), Decimal("0"))
    if raw_total * 2 > MAX_DOC_TOTAL:  # headroom for GST (40 % at most)
        raise DomainError(422, "Order total is too large")
    items = catalog.items_by_ids(db, ctx.tenant_id, [l["item_id"] for l in lines])
    so = SalesOrder(tenant_id=ctx.tenant_id, customer_id=customer_id, warehouse_id=warehouse_id,
                    number=next_number(db, ctx.tenant_id, "SO"), place_of_supply=pos,
                    supply=gst.supply(company.gst_state_code, pos), price_basis="exclusive", tax_mode="line",
                    customer_gstin=cust.gstin)
    taxes = []
    for ln in lines:
        item = items[ln["item_id"]]
        t = gst.line_tax(ln["qty"], ln["unit_price"], item.gst_rate, company.gst_state_code, pos)
        taxes.append(t)
        so.lines.append(SOLine(item_id=ln["item_id"], qty=ln["qty"], unit_price=ln["unit_price"], hsn_code=item.hsn_code,
                               gst_rate=item.gst_rate, taxable_value=t.taxable, cgst=t.cgst, sgst=t.sgst, igst=t.igst))
    amounts = gst.totals(taxes)
    so.net_total, so.tax_total = amounts["net"], amounts["tax"]
    db.add(so)
    db.flush()
    audit(db, ctx, "sales_order", so.id, "create", {"net": str(so.net_total), "tax": str(so.tax_total),
          "place_of_supply": pos})
    return so


def get_so(db: Session, ctx: Ctx, so_id: int, lock: bool = True) -> SalesOrder:
    """The order row locked until commit, read fresh, and its lines read fresh once the lock is held (their shipped_qty
    changes only under that lock)."""
    q = select(SalesOrder).where(SalesOrder.id == so_id, SalesOrder.tenant_id == ctx.tenant_id)
    q = q.with_for_update() if lock else q
    so = db.scalar(q.options(selectinload(SalesOrder.lines)).execution_options(populate_existing=True))
    if not so:
        raise DomainError(404, "Sales order not found")
    return so


def list_sos(db: Session, tenant_id: int, status: str | None, customer_id: int | None, limit: int, offset: int):
    """Newest first, lines loaded."""
    q = select(SalesOrder).where(SalesOrder.tenant_id == tenant_id)
    if status:
        q = q.where(SalesOrder.status == status)
    if customer_id is not None:
        q = q.where(SalesOrder.customer_id == customer_id)
    q = q.options(selectinload(SalesOrder.lines))
    return db.scalars(q.order_by(SalesOrder.id.desc()).limit(limit).offset(offset))


def find_so(db: Session, tenant_id: int, so_id: int) -> SalesOrder:
    """For reading: no lock, lines loaded."""
    q = select(SalesOrder).where(SalesOrder.id == so_id, SalesOrder.tenant_id == tenant_id)
    so = db.scalar(q.options(selectinload(SalesOrder.lines)))
    if not so:
        raise DomainError(404, "Sales order not found")
    return so


def _postings(db: Session, tenant_id: int, so_id: int) -> list[tuple[str, int]]:
    """The journal entries of a sales order, kept in date order: its shipments, invoices and payments from before
    receipts (PAYMENT), since roadmap 1.6 those of every receipt applied to its invoices (RECEIPT), as payments were
    before, and since 1.7 its returns and credit notes (SO_RETURN, CREDIT_NOTE, ref the order as shipments and
    invoices)."""
    return [("SO_SHIP", so_id), ("INVOICE", so_id), ("PAYMENT", so_id), ("SO_RETURN", so_id), ("CREDIT_NOTE", so_id),
            *(("RECEIPT", r) for r in receipts.receipt_ids_for_orders(db, tenant_id, [so_id]))]


def _move(so: SalesOrder, frm: str, to: str):
    if so.status != frm:
        raise DomainError(409, f"Order is {so.status}, expected {frm}")
    so.status = to


def _reservation(so: SalesOrder) -> list:
    """What a confirmed order holds (roadmap 1.1): each line's quantity at the order's warehouse."""
    return [inventory.ReservationLine(ln.id, ln.item_id, so.warehouse_id, ln.qty) for ln in so.lines]


def confirm(db: Session, ctx: Ctx, so_id: int):
    """Reserves the order's stock (roadmap 1.1): 409 "Insufficient stock" when a line is short of what is available
    (on hand - reserved), or when the warehouse's stock is not for sale (1.7), and the order stays a draft."""
    so = get_so(db, ctx, so_id)
    _move(so, "draft", "confirmed")
    inventory.ensure_sellable(db, ctx.tenant_id, so.warehouse_id)
    inventory.reserve(db, ctx, "SO", so.id, _reservation(so))
    audit(db, ctx, "sales_order", so.id, "confirm")
    return so


def cancel(db: Session, ctx: Ctx, so_id: int, reason: str):
    """Cancels a draft or confirmed order whole (roadmap 1.2), or a partially shipped order's unshipped rest (1.5), the
    reason and which of the two (scope) in the audit log; the stock reserved for what is cancelled is released. Nothing
    was posted for it, so nothing is reversed. A shipped order is not cancelled: its goods come back by a return (1.7);
    a cancelled order takes no further step."""
    so = get_so(db, ctx, so_id)
    if so.status == "partially_shipped":
        return _cancel_rest(db, ctx, so, reason)
    if so.status not in ("draft", "confirmed"):
        raise DomainError(409, f"Cannot cancel an order in status {so.status}")
    if so.status == "confirmed":
        inventory.unreserve(db, ctx, "SO", so.id, "RELEASE")
    so.status = "cancelled"
    audit(db, ctx, "sales_order", so.id, "cancel", {"reason": reason, "scope": "whole order"})
    return so


def _cancel_rest(db: Session, ctx: Ctx, so: SalesOrder, reason: str) -> SalesOrder:
    """Cancels what is left to ship of each line (cancelled_qty), releases the stock reserved for it, prices the order
    for what it ships in the end (_reprice) and settles its status: shipped, or invoiced (paid) when every shipment is
    invoiced. The order is locked; lock order: order, the stock rows (unreserve)."""
    rest = {ln.id: final_qty(ln) - ln.shipped_qty for ln in so.lines}
    held = inventory.reserved_for(db, ctx.tenant_id, "SO", so.id)
    missing = [i for i, q in rest.items() if held.get(i, 0) != q]
    if missing:   # only data written by hand: confirm and the 1.1 migration reserve every confirmed order
        log.warning("sales order %s of company %s cannot cancel its rest: reservation_missing on lines %s", so.id,
                    ctx.tenant_id, missing)
        raise DomainError(409, "This order's stock is not reserved", {"code": "reservation_missing", "line_ids": missing})
    inventory.unreserve(db, ctx, "SO", so.id, "RELEASE")
    before = {"net": str(so.net_total.quantize(CENT)), "tax": str(so.tax_total.quantize(CENT))}
    for ln in so.lines:
        ln.cancelled_qty += rest[ln.id]
    _reprice(db, so)
    _settle(so)
    audit(db, ctx, "sales_order", so.id, "cancel", {
        "reason": reason, "scope": "unshipped rest",
        "lines": [{"line_id": i, "cancelled_qty": str(q.quantize(Q4))} for i, q in sorted(rest.items()) if q > 0],
        "before": before, "after": {"net": str(so.net_total.quantize(CENT)), "tax": str(so.tax_total.quantize(CENT))}})
    return so


def _reprice(db: Session, so: SalesOrder) -> None:
    """The order's amounts for its final quantities, once a rest is cancelled (roadmap 1.5), so that its invoices add up
    to it. A line whose final quantity is all invoiced is what its invoices took; any other line is taxed again on its
    final quantity (its frozen rate and the order's supply), which its last invoice completes. A flat order (before 1.4)
    all invoiced is what its invoices took; otherwise its lines' final value at its own rate."""
    done = _invoiced_so_far(db, so.tenant_id, so.id)
    if so.tax_mode == "flat":
        if all(ln.invoiced_qty == final_qty(ln) for ln in so.lines):
            net = sum((d["taxable"] for d in done.values()), ZERO)
            tax = sum((d["tax"] for d in done.values()), ZERO)
        else:
            net = sum((gst.round_paisa(final_qty(ln) * ln.unit_price) for ln in so.lines), ZERO)
            tax = gst.round_paisa(net * so.tax_total / so.net_total) if so.net_total else ZERO
        so.net_total, so.tax_total = net, tax
        return
    for ln in so.lines:
        if ln.invoiced_qty == final_qty(ln):
            d = done.get(ln.id)
            amounts = (d["taxable"], d["cgst"], d["sgst"], d["igst"]) if d else (ZERO, ZERO, ZERO, ZERO)
        else:
            t = gst.split_tax(final_qty(ln), ln.unit_price, ln.gst_rate, so.supply)
            amounts = (t.taxable, t.cgst, t.sgst, t.igst)
        ln.taxable_value, ln.cgst, ln.sgst, ln.igst = amounts
    so.net_total = sum((ln.taxable_value for ln in so.lines), ZERO)
    so.tax_total = sum((ln.cgst + ln.sgst + ln.igst for ln in so.lines), ZERO)


SHIPPABLE = ("confirmed", "partially_shipped")


def _shipped_status(so: SalesOrder) -> str:
    """Derived from the lines (roadmap 1.3): everything shipped (of the final quantities, 1.5), nothing shipped, or
    some."""
    if all(ln.shipped_qty == final_qty(ln) for ln in so.lines):
        return "shipped"
    return "confirmed" if all(ln.shipped_qty == 0 for ln in so.lines) else "partially_shipped"


def _settle(so: SalesOrder) -> None:
    """The status of a confirmed or later order from its lines and payments (roadmap 1.5): partially shipped, shipped
    or confirmed as its shipments leave it (_shipped_status); invoiced once nothing is left to ship and every posted
    shipment is invoiced; paid once it is invoiced and nothing is due (an order invoiced at 0 too: R25), what its
    credit notes gave back counting as settled (1.7: an order all returned and credited is paid)."""
    status = _shipped_status(so)
    if status == "shipped" and all(ln.invoiced_qty == ln.shipped_qty for ln in so.lines):
        status = "paid" if so.paid == so.invoiced - (so.credited or ZERO) else "invoiced"
    so.status = status


def ship(db: Session, ctx: Ctx, so_id: int, posting_date: date | None = None):
    """Ships everything still to ship, from the order's warehouse, as one shipment (a confirmed order whole, a partially
    shipped one its rest)."""
    so = get_so(db, ctx, so_id)
    _ensure_shippable(so)
    _ship(db, ctx, so, so.warehouse_id, [(ln, final_qty(ln) - ln.shipped_qty) for ln in so.lines], posting_date)
    return so


def create_shipment(db: Session, ctx: Ctx, so_id: int, lines: list[dict], warehouse_id: int | None = None,
                    posting_date: date | None = None) -> tuple[Shipment, SalesOrder]:
    """Ships these quantities of the order's lines ([{line_id, qty}], roadmap 1.3) from warehouse_id (default the
    order's): one shipment, its cost of goods sold posted, exactly its quantities consumed from the lines'
    reservation; the rest stays reserved. 409 over the quantity left to ship; 422 a line not on the order or listed
    twice. The warehouse must be the one the stock is reserved at (today the order's): 409 "wrong_warehouse"."""
    so = get_so(db, ctx, so_id)
    _ensure_shippable(so)
    wh_id = so.warehouse_id if warehouse_id is None else warehouse_id
    if wh_id != so.warehouse_id:
        inventory.ensure_warehouse(db, ctx.tenant_id, wh_id)
        raise DomainError(409, "This order's stock is reserved at another warehouse",
                          {"code": "wrong_warehouse", "reserved_at": so.warehouse_id})
    by_id, seen = {ln.id: ln for ln in so.lines}, set()
    for r in lines:
        if r["line_id"] not in by_id:
            raise DomainError(422, f"Line {r['line_id']} is not on this order")
        if r["line_id"] in seen:
            raise DomainError(422, f"Line {r['line_id']} is listed twice")
        seen.add(r["line_id"])
    return _ship(db, ctx, so, wh_id, [(by_id[r["line_id"]], r["qty"]) for r in lines], posting_date), so


def _ensure_shippable(so: SalesOrder) -> None:
    if so.status not in SHIPPABLE:
        raise DomainError(409, f"Order is {so.status}, expected confirmed")


def _ship(db: Session, ctx: Ctx, so: SalesOrder, wh_id: int, lines: list[tuple[SOLine, Decimal]],
          posting_date: date | None) -> Shipment:
    """The order is locked and shippable. Lock order: order, its warehouse (FOR SHARE: its stock must be for sale,
    roadmap 1.7), finance settings (posting_date), the stock rows of the shipment's lines in one sorted pass, then the
    number counter (in _post_shipment)."""
    inventory.ensure_sellable(db, ctx.tenant_id, wh_id)
    lines = [(ln, qty) for ln, qty in lines if qty > 0]
    for ln, qty in lines:
        if ln.shipped_qty + qty > final_qty(ln):
            raise DomainError(409, "Shipment exceeds the quantity left to ship", {
                "line_id": ln.id, "ordered": str(ln.qty.quantize(Q4)), "shipped": str(ln.shipped_qty.quantize(Q4)),
                "to_ship": str((final_qty(ln) - ln.shipped_qty).quantize(Q4))})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(db, ctx.tenant_id, so.id))
    inventory.lock_balances(db, ctx.tenant_id, issues=[(ln.item_id, wh_id) for ln, _ in lines])
    held = inventory.reserved_for(db, ctx.tenant_id, "SO", so.id)
    missing = [ln.id for ln in so.lines if held.get(ln.id, 0) != final_qty(ln) - ln.shipped_qty]
    if missing:   # only data written by hand: confirm and the 1.1 migration reserve every confirmed order
        log.warning("sales order %s of company %s cannot ship: reservation_missing on lines %s", so.id, ctx.tenant_id,
                    missing)
        raise DomainError(409, "This order's stock is not reserved", {"code": "reservation_missing", "line_ids": missing})
    # frees exactly what the issues below take; the rest stays reserved for the order
    inventory.unreserve(db, ctx, "SO", so.id, "CONSUME",
                        [inventory.ReservationLine(ln.id, ln.item_id, wh_id, qty) for ln, qty in lines])
    shipment = _post_shipment(db, ctx, so, wh_id, lines, day)
    _settle(so)
    audit(db, ctx, "sales_order", so.id, "ship", {"shipment_id": shipment.id, "number": shipment.number,
          "cogs": str(shipment.value), "posting_date": day.isoformat()})
    return shipment


def _post_shipment(db: Session, ctx: Ctx, so: SalesOrder, wh_id: int, lines: list[tuple[SOLine, Decimal]],
                   day: date) -> Shipment:
    """Issues each (order line, qty) from wh_id at its moving-average cost, posts the cost of goods sold (Dr 5000 /
    Cr 1200, SO_SHIP of the order) and records the shipment; the lines' shipped_qty grows by what shipped. The stock
    rows are locked and the reservation consumed already. The number comes last (its counter row is the last lock)."""
    cogs, rows = Decimal("0"), []
    for ln, qty in sorted(lines, key=lambda x: (x[0].item_id, x[0].id)):   # rows locked; ledger in item order
        moved = inventory.issue(db, ctx, ln.item_id, wh_id, qty, "SO_SHIP", so.id, entry_date=day)
        cogs += moved.value
        rows.append(ShipmentLine(tenant_id=ctx.tenant_id, so_line_id=ln.id, item_id=ln.item_id, qty=qty,
                                 value=moved.value, ledger_id=moved.ledger_id))
        ln.shipped_qty += qty
    number = next_number(db, ctx.tenant_id, "SH", fy_label(day))
    entry = finance.post_journal(db, ctx.tenant_id, "SO_SHIP", so.id, f"Shipped {so.number} ({number})",
                                 [("5000", cogs, 0), ("1200", 0, cogs)], entry_date=day, user_id=ctx.user_id)
    shipment = Shipment(tenant_id=ctx.tenant_id, number=number, so_id=so.id, warehouse_id=wh_id, entry_date=day,
                        value=cogs, entry_id=entry.id, created_by=ctx.user_id, lines=rows)
    db.add(shipment)
    db.flush()
    return shipment


def invoice(db: Session, ctx: Ctx, so_id: int, posting_date: date | None = None):
    """Invoices a fully shipped order: one invoice per posted shipment not invoiced yet (roadmap 1.5), dated
    posting_date (default the company's today). The order is then invoiced, or paid when nothing is due (an order at
    price 0: R25)."""
    so = get_so(db, ctx, so_id)
    if so.status != "shipped":
        raise DomainError(409, f"Order is {so.status}, expected shipped")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(db, ctx.tenant_id, so.id))
    made = [_invoice_shipment(db, ctx, so, s, day) for s in _uninvoiced_shipments(db, ctx.tenant_id, so.id)]
    _settle(so)
    audit(db, ctx, "sales_order", so.id, "invoice", {"invoices": [i.number for i in made],
          "gross": str(sum((i.total for i in made), Decimal("0"))), "posting_date": day.isoformat()})
    return so


ZERO = Decimal("0.00")
TAX_PARTS = ("cgst", "sgst", "igst")


def invoice_shipment(db: Session, ctx: Ctx, so_id: int, shipment_id: int,
                     posting_date: date | None = None) -> tuple[Invoice, SalesOrder]:
    """Invoices one posted shipment of the order (roadmap 1.5), dated posting_date (default the company's today, on or
    after the order's last posting): its invoice and the order, whose status follows (partially shipped or shipped
    while other shipments wait; invoiced, or paid with nothing due, by the last). 404 another order's or an unknown
    shipment; 409 a reversed shipment or one already invoiced (detail: its invoice). Lock order: order, shipment,
    finance settings, the number counter."""
    so = get_so(db, ctx, so_id)
    shipment = db.scalar(select(Shipment).where(Shipment.tenant_id == ctx.tenant_id, Shipment.id == shipment_id,
                                                Shipment.so_id == so.id)
                         .with_for_update().execution_options(populate_existing=True))
    if shipment is None:
        raise DomainError(404, "Shipment not found")
    if shipment.status != "posted":
        raise DomainError(409, "This shipment is reversed")
    done = shipment_invoices(db, ctx.tenant_id, [shipment.id]).get(shipment.id)
    if done:
        raise DomainError(409, "This shipment is already invoiced", {"invoice_id": done[0], "number": done[1]})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(db, ctx.tenant_id, so.id))
    inv = _invoice_shipment(db, ctx, so, shipment, day)
    _settle(so)
    audit(db, ctx, "sales_order", so.id, "invoice", {"invoices": [inv.number], "shipment_id": shipment.id,
          "gross": str(inv.total), "posting_date": day.isoformat()})
    return inv, so


def shipment_invoices(db: Session, tenant_id: int, shipment_ids) -> dict[int, tuple[int, str]]:
    """{shipment id: (invoice id, number)} of those shipments that are invoiced (an invoice from before 1.5 may cover
    several shipments of its order)."""
    ids = list(shipment_ids)
    if not ids:
        return {}
    rows = db.execute(select(ShipmentLine.shipment_id, Invoice.id, Invoice.number)
                      .join(InvoiceLine, (InvoiceLine.tenant_id == ShipmentLine.tenant_id)
                            & (InvoiceLine.shipment_line_id == ShipmentLine.id))
                      .join(Invoice, (Invoice.tenant_id == InvoiceLine.tenant_id) & (Invoice.id == InvoiceLine.invoice_id))
                      .where(ShipmentLine.tenant_id == tenant_id, ShipmentLine.shipment_id.in_(ids)).distinct()).all()
    return {r[0]: (r[1], r[2]) for r in rows}


def _uninvoiced_shipments(db: Session, tenant_id: int, so_id: int) -> list[Shipment]:
    """The order's posted shipments none of whose lines is on an invoice, oldest first."""
    posted = _posted_shipments(db, tenant_id, so_id)
    billed = shipment_invoices(db, tenant_id, [s.id for s in posted])
    return [s for s in posted if s.id not in billed]


def _invoiced_so_far(db: Session, tenant_id: int, so_id: int) -> dict[int, dict]:
    """{order line id: quantity and amounts its invoices took so far}."""
    rows = db.execute(select(InvoiceLine.so_line_id, func.sum(InvoiceLine.qty), func.sum(InvoiceLine.taxable_value),
                             func.sum(InvoiceLine.cgst), func.sum(InvoiceLine.sgst), func.sum(InvoiceLine.igst),
                             func.sum(InvoiceLine.tax))
                      .join(Invoice, (Invoice.tenant_id == InvoiceLine.tenant_id) & (Invoice.id == InvoiceLine.invoice_id))
                      .where(InvoiceLine.tenant_id == tenant_id, Invoice.so_id == so_id)
                      .group_by(InvoiceLine.so_line_id)).all()
    return {r[0]: {"qty": Decimal(r[1]), "taxable": Decimal(r[2]), "cgst": Decimal(r[3] or 0), "sgst": Decimal(r[4] or 0),
                   "igst": Decimal(r[5] or 0), "tax": Decimal(r[6])} for r in rows}


def final_qty(ln: SOLine) -> Decimal:
    """What a line will ship and bill in the end: ordered, less any cancelled rest (roadmap 1.5)."""
    return ln.qty - (ln.cancelled_qty or ZERO)


def _invoice_lines(so: SalesOrder, shipment: Shipment, prev: dict, items: dict) -> list[InvoiceLine]:
    """The invoice lines of one shipment (roadmap 1.5). Per-line orders: each line taxed as its order line was (its
    frozen rate, the order's supply) on the shipped quantity; the invoice that completes an order line takes what is
    left of the line's amounts (its frozen tax, or after a cancelled rest that of its final quantity: _reprice), so a
    line's invoices add up exactly to it. Flat
    orders (before 1.4): the order's own rate (tax / net) on each line; the invoice that completes the order takes what
    is left of its net and tax."""
    by_id, zero = {ln.id: ln for ln in so.lines}, {"qty": ZERO, "taxable": ZERO, "cgst": ZERO, "sgst": ZERO, "igst": ZERO,
                                                   "tax": ZERO}
    out = []
    for sl in sorted(shipment.lines, key=lambda x: x.id):
        ol, before = by_id[sl.so_line_id], prev.get(sl.so_line_id, zero)
        item = items[ol.item_id]
        common = dict(tenant_id=so.tenant_id, so_line_id=ol.id, shipment_line_id=sl.id, item_id=ol.item_id,
                      description=item.name, uom=item.uom, qty=sl.qty, unit_price=ol.unit_price)
        if so.tax_mode == "flat":
            taxable = gst.round_paisa(sl.qty * ol.unit_price)
            tax = gst.round_paisa(taxable * so.tax_total / so.net_total) if so.net_total else ZERO
            out.append(InvoiceLine(**common, taxable_value=taxable, tax=tax))
            continue
        if before["qty"] + sl.qty == final_qty(ol):           # this invoice completes the line: it takes the rest
            amounts = {"taxable": ol.taxable_value - before["taxable"],
                       **{p: getattr(ol, p) - before[p] for p in TAX_PARTS}}
        else:
            t = gst.split_tax(sl.qty, ol.unit_price, ol.gst_rate, so.supply)
            amounts = {"taxable": t.taxable, **{p: getattr(t, p) for p in TAX_PARTS}}
        out.append(InvoiceLine(**common, hsn_code=ol.hsn_code, gst_rate=ol.gst_rate, taxable_value=amounts["taxable"],
                               cgst=amounts["cgst"], sgst=amounts["sgst"], igst=amounts["igst"],
                               tax=amounts["cgst"] + amounts["sgst"] + amounts["igst"]))
    if so.tax_mode == "flat":                                # the invoice that completes the order takes the rest
        done = {ln.id: prev.get(ln.id, zero)["qty"] for ln in so.lines}
        for il in out:
            done[il.so_line_id] += il.qty
        if out and all(done[ln.id] == final_qty(ln) for ln in so.lines):
            net = sum((p["taxable"] for p in prev.values()), ZERO) + sum((il.taxable_value for il in out), ZERO)
            tax = sum((p["tax"] for p in prev.values()), ZERO) + sum((il.tax for il in out), ZERO)
            out[-1].taxable_value += so.net_total - net
            out[-1].tax += so.tax_total - tax
    return out


def _invoice_shipment(db: Session, ctx: Ctx, so: SalesOrder, shipment: Shipment, day: date) -> Invoice:
    """One shipment's invoice (roadmap 1.5), dated day, due day plus the customer's payment terms, the seller and the
    buyer as they are now, posted Dr 1100 / Cr 4000 / Cr 2101, 2102, 2103 (flat: 2100), numbered last."""
    company = identity.get_tenant(db, ctx.tenant_id)
    if not company.gstin:
        raise DomainError(409, GSTIN_MISSING, {"code": "gstin_missing"})
    customer = partners.get_partner(db, so.customer_id)
    items = catalog.items_by_ids(db, ctx.tenant_id, [ln.item_id for ln in so.lines])
    lines = _invoice_lines(so, shipment, _invoiced_so_far(db, ctx.tenant_id, so.id), items)
    net = sum((il.taxable_value for il in lines), ZERO)
    split = {p: sum((getattr(il, p) or ZERO for il in lines), ZERO) for p in TAX_PARTS}
    tax = sum((il.tax for il in lines), ZERO)
    number = next_number(db, ctx.tenant_id, "INV", fy_short(day), width=6)
    credits = [("2100", 0, tax)] if so.tax_mode == "flat" else \
        [(code, 0, split[p]) for code, p in (("2101", "cgst"), ("2102", "sgst"), ("2103", "igst"))]
    entry = finance.post_journal(db, ctx.tenant_id, "INVOICE", so.id, f"Invoice {number} ({so.number})",
                                 [("1100", net + tax, 0), ("4000", 0, net), *credits], entry_date=day, user_id=ctx.user_id)
    inv = Invoice(tenant_id=ctx.tenant_id, number=number, so_id=so.id, customer_id=so.customer_id, invoice_date=day,
                  due_date=day + timedelta(days=customer.payment_terms_days), tax_mode=so.tax_mode,
                  place_of_supply=so.place_of_supply, supply=so.supply, net_total=net, cgst_total=split["cgst"],
                  sgst_total=split["sgst"], igst_total=split["igst"], tax_total=tax, total=net + tax, entry_id=entry.id,
                  seller_name=company.name, seller_address=company.address, seller_gstin=company.gstin,
                  seller_state=company.gst_state_code, buyer_name=customer.name, buyer_address=customer.address,
                  buyer_gstin=so.customer_gstin if so.tax_mode == "line" else customer.gstin,
                  buyer_state=customer.state_code, created_by=ctx.user_id, lines=lines)
    db.add(inv)
    db.flush()
    db.add(InvoiceBalance(tenant_id=ctx.tenant_id, invoice_id=inv.id, total=inv.total, allocated=ZERO))  # 1.6
    by_id = {ln.id: ln for ln in so.lines}
    for il in lines:
        by_id[il.so_line_id].invoiced_qty += il.qty
    so.invoiced += inv.total
    db.flush()
    return inv


def invoices(db: Session, tenant_id: int, so_id: int) -> list[Invoice]:
    """The order's invoices, oldest first, lines loaded."""
    so = find_so(db, tenant_id, so_id)
    return list(db.scalars(select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.so_id == so.id)
                           .options(selectinload(Invoice.lines)).order_by(Invoice.id)))


# open: unpaid or partly paid (roadmap 1.6); credited: all of it given back by credit notes (1.7)
PAYMENT_STATUSES = ("unpaid", "partly_paid", "paid", "credited", "open")


def list_invoices(db: Session, tenant_id: int, customer_id: int | None, start: date | None, end: date | None,
                  limit: int, offset: int, payment_status: str | None = None) -> list[tuple[Invoice, str]]:
    """The company's invoices, newest first, with their order's number: of one customer, dated start to end, by what is
    paid on them (payment_status: unpaid, partly_paid, paid, credited, or open: unpaid or partly paid)."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    if payment_status is not None and payment_status not in PAYMENT_STATUSES:
        raise DomainError(422, "Unknown payment status", {"allowed": list(PAYMENT_STATUSES)})
    q = select(Invoice, SalesOrder.number).join(SalesOrder, (SalesOrder.tenant_id == Invoice.tenant_id)
                                                & (SalesOrder.id == Invoice.so_id)).where(Invoice.tenant_id == tenant_id)
    if payment_status is not None:
        q = q.join(InvoiceBalance, (InvoiceBalance.tenant_id == Invoice.tenant_id) & (InvoiceBalance.invoice_id == Invoice.id))
        settled = InvoiceBalance.allocated + InvoiceBalance.credited
        all_credited = (InvoiceBalance.total > 0) & (InvoiceBalance.credited == InvoiceBalance.total)
        q = q.where({"unpaid": (InvoiceBalance.allocated == 0) & (settled < InvoiceBalance.total),
                     "partly_paid": (InvoiceBalance.allocated > 0) & (settled < InvoiceBalance.total),
                     "paid": (settled == InvoiceBalance.total) & ~all_credited,
                     "credited": all_credited,
                     "open": settled < InvoiceBalance.total}[payment_status])
    if customer_id is not None:
        q = q.where(Invoice.customer_id == customer_id)
    if start:
        q = q.where(Invoice.invoice_date >= start)
    if end:
        q = q.where(Invoice.invoice_date <= end)
    q = q.options(selectinload(Invoice.lines)).order_by(Invoice.invoice_date.desc(), Invoice.id.desc())
    return [tuple(r) for r in db.execute(q.limit(limit).offset(offset)).all()]


def get_invoice(db: Session, tenant_id: int, invoice_id: int) -> tuple[Invoice, str]:
    """One invoice with its order's number; 404 for another company's or an unknown one."""
    row = db.execute(select(Invoice, SalesOrder.number).join(SalesOrder, (SalesOrder.tenant_id == Invoice.tenant_id)
                                                             & (SalesOrder.id == Invoice.so_id))
                     .where(Invoice.tenant_id == tenant_id, Invoice.id == invoice_id)
                     .options(selectinload(Invoice.lines))).first()
    if row is None:
        raise DomainError(404, "Invoice not found")
    return tuple(row)


def invoices_by_entries(db: Session, tenant_id: int, entry_ids) -> dict[int, Invoice]:
    """{entry id: invoice} of the company's invoices posted by those journal entries, lines loaded (reports)."""
    ids = list(entry_ids)
    if not ids:
        return {}
    return {i.entry_id: i for i in db.scalars(select(Invoice).where(Invoice.tenant_id == tenant_id,
                                                                    Invoice.entry_id.in_(ids))
                                              .options(selectinload(Invoice.lines)))}


def credit_notes_by_entries(db: Session, tenant_id: int, entry_ids) -> dict[int, CreditNote]:
    """{entry id: credit note} of the company's credit notes posted by those journal entries, lines loaded (the GST
    summary, roadmap 1.7)."""
    ids = list(entry_ids)
    if not ids:
        return {}
    return {n.entry_id: n for n in db.scalars(select(CreditNote).where(CreditNote.tenant_id == tenant_id,
                                                                       CreditNote.entry_id.in_(ids))
                                              .options(selectinload(CreditNote.lines)))}


def takes_payment(so: SalesOrder) -> bool:
    """Whether the order takes a customer payment now (roadmap 1.5): it has invoices and is not paid or cancelled; up to
    what they leave due (invoiced - credited - paid, roadmap 1.7)."""
    return so.status in ("partially_shipped", "shipped", "invoiced") and any(ln.invoiced_qty for ln in so.lines)


def receive_payment(db: Session, ctx: Ctx, so_id: int, amount: Decimal, posting_date: date | None = None):
    """A customer payment of the order: once it has invoices, up to what they leave due (invoiced - paid), also while
    other shipments wait (1.5). Since 1.6 a customer receipt applied to the order's invoices oldest first
    (receipts.pay_order); the order is paid once invoiced with nothing due."""
    return receipts.pay_order(db, ctx, so_id, amount, posting_date)


def shipments(db: Session, tenant_id: int, so_id: int) -> list[Shipment]:
    """The order's shipments, oldest first, lines loaded."""
    so = find_so(db, tenant_id, so_id)
    return list(db.scalars(select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.so_id == so.id)
                           .options(selectinload(Shipment.lines)).order_by(Shipment.id)))


def _posted_shipments(db: Session, tenant_id: int, so_id: int) -> list[Shipment]:
    return list(db.scalars(select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.so_id == so_id,
                                                  Shipment.status == "posted").order_by(Shipment.id)))


def reverse_shipment(db: Session, ctx: Ctx, so_id: int, reason: str, posting_date: date | None = None):
    """Undoes the order's one shipment (the call from before shipments had ids): with more than one posted, 409 naming
    them, to be reversed each by its id."""
    so = get_so(db, ctx, so_id)
    _ensure_reversible(so)
    posted = _posted_shipments(db, ctx.tenant_id, so.id)
    if len(posted) > 1:
        raise DomainError(409, "This order has more than one shipment: reverse each one by its id",
                          {"shipment_ids": [s.id for s in posted]})
    if not posted:   # only data written by hand: a shipped order has a posted shipment
        raise RuntimeError(f"sales order {so.id} is {so.status} with no posted shipment")
    _reverse(db, ctx, so, posted[0].id, reason, posting_date)
    return so


def reverse_one_shipment(db: Session, ctx: Ctx, so_id: int, shipment_id: int, reason: str,
                         posting_date: date | None = None):
    """Undoes one shipment of the order: its stock comes back at the cost it left with, its COGS entry is reversed and
    its quantities are reserved again and no longer count as shipped; the order is partially shipped, or confirmed
    when no shipment stays posted. Only a shipment not invoiced: an invoice needs a credit note (1.7)."""
    so = get_so(db, ctx, so_id)
    shipment = _locked_shipment(db, ctx, so, shipment_id)
    _ensure_reversible(so)
    _reverse(db, ctx, so, shipment.id, reason, posting_date)
    return so


def _ensure_reversible(so: SalesOrder) -> None:
    if so.status not in ("shipped", "partially_shipped"):
        raise DomainError(409, f"Order is {so.status}, expected shipped")


def _locked_shipment(db: Session, ctx: Ctx, so: SalesOrder, shipment_id: int) -> Shipment:
    shipment = db.scalar(select(Shipment).where(Shipment.tenant_id == ctx.tenant_id, Shipment.id == shipment_id,
                                                Shipment.so_id == so.id)
                         .with_for_update().execution_options(populate_existing=True))
    if shipment is None:
        raise DomainError(404, "Shipment not found")
    if shipment.status == "reversed":
        raise DomainError(409, "Already reversed")
    return shipment


def _reverse(db: Session, ctx: Ctx, so: SalesOrder, shipment_id: int, reason: str, posting_date: date | None):
    """Reverses one posted shipment of the order (locked already): its movements come back at the value they left with,
    its entry is reversed, its quantities are reserved again at its warehouse (the stock that came back covers them)
    and no longer count as shipped; the order's status follows its lines. Lock order: order, shipment, finance
    settings, the stock rows (reverse() locks them in one sorted pass; reserve() adds none)."""
    shipment = _locked_shipment(db, ctx, so, shipment_id)
    if shipment_invoices(db, ctx.tenant_id, [shipment.id]):
        raise DomainError(409, "This shipment is invoiced: it needs a credit note (roadmap 1.7)")
    identity.ensure_may_reverse(ctx, {shipment.created_by})
    inventory.ensure_sellable(db, ctx.tenant_id, shipment.warehouse_id)    # its quantities are reserved there again
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(db, ctx.tenant_id, so.id))
    value = inventory.reverse(db, ctx, [ln.ledger_id for ln in shipment.lines], entry_date=day)
    inventory.reserve(db, ctx, "SO", so.id, [inventory.ReservationLine(ln.so_line_id, ln.item_id,
                                                                       shipment.warehouse_id, ln.qty)
                                             for ln in shipment.lines])
    finance.reverse_entry(db, ctx, shipment.entry_id, f"Reversal of shipment {shipment.number} of {so.number}",
                          entry_date=day)
    by_id = {ln.id: ln for ln in so.lines}
    for ln in shipment.lines:
        by_id[ln.so_line_id].shipped_qty -= ln.qty
    shipment.status = "reversed"
    _settle(so)
    audit(db, ctx, "sales_order", so.id, "reverse_shipment", {"shipment_id": shipment.id, "number": shipment.number,
          "reason": reason, "value": str(value), "posting_date": day.isoformat()})
    return shipment


def payments(db: Session, tenant_id: int, so_id: int) -> list[dict]:
    """The order's customer payments, oldest first: the receipts applied to its invoices (roadmap 1.6), each as id (the
    receipt's journal entry, as before receipts), posting_date, amount (what it applied to this order), reversed, and
    the receipt (receipt_id, number)."""
    so = find_so(db, tenant_id, so_id)
    return [{"id": r.entry_id, "posting_date": r.receipt_date, "amount": amount, "reversed": r.status == "reversed",
             "receipt_id": r.id, "number": r.number} for r, amount in receipts.order_receipts(db, tenant_id, so.id)]


def reverse_payment(db: Session, ctx: Ctx, so_id: int, payment_id: int, reason: str, posting_date: date | None = None):
    """Undoes one customer payment of the order (a bounced cheque, a payment keyed against the wrong order): its
    receipt is reversed (receipts.reverse_receipt), so the order owes it again; a paid order is invoiced again. 404 a
    payment that is not one of this order's; 409 a receipt that pays other invoices too (reverse it as a receipt)."""
    so = find_so(db, ctx.tenant_id, so_id)
    found = next(((r, a) for r, a in receipts.order_receipts(db, ctx.tenant_id, so.id) if r.entry_id == payment_id), None)
    if found is None:
        raise DomainError(404, "Payment not found")
    _, day = receipts.reverse_receipt(db, ctx, found[0].id, reason, posting_date, only_order=so.id)
    so = get_so(db, ctx, so_id)
    audit(db, ctx, "sales_order", so.id, "reverse_payment", {"payment_id": payment_id, "reason": reason,
          "amount": str(found[1]), "posting_date": day.isoformat()})
    return so


def receivables(db: Session, tenant_id: int) -> dict:
    """Orders whose invoices are not fully paid (also while other shipments wait, roadmap 1.5): each with its invoice
    date (its first invoice's), due date (that of its oldest invoice with something still open), days overdue as of
    the company's today, total (what is invoiced), credited (what its credit notes gave back, roadmap 1.7), paid and
    open. Most overdue first. Their total is the receivables account's balance, returned with it (account_balance);
    advances: what customers' receipts keep unallocated (2300, roadmap 1.6), and net: total less advances."""
    orders = db.scalars(select(SalesOrder).where(SalesOrder.tenant_id == tenant_id,
                                                 SalesOrder.invoiced > SalesOrder.paid + SalesOrder.credited)
                        .order_by(SalesOrder.id)).all()
    by_order: dict[int, list[Invoice]] = {}
    for inv in db.scalars(select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.so_id.in_([so.id for so in orders]))
                          .order_by(Invoice.invoice_date, Invoice.id)):
        by_order.setdefault(inv.so_id, []).append(inv)
    bals = receipts.balances(db, tenant_id, [i.id for invs in by_order.values() for i in invs])
    customers = {p.id: p for p in partners.list_partners(db, tenant_id, "customer")}
    today = finance.today(db, tenant_id)
    rows = []
    for so in orders:
        total, invs = so.invoiced.quantize(CENT), by_order.get(so.id, [])
        open_inv = next((i for i in invs if receipts._open(bals[i.id]) > 0), None)
        customer = customers.get(so.customer_id)
        day = invs[0].invoice_date if invs else None
        due = open_inv.due_date if open_inv else None
        rows.append({"so_id": so.id, "so_number": so.number, "customer_id": so.customer_id,
                     "customer": customer.name if customer else None, "invoice_date": day, "due_date": due,
                     "days_overdue": max((today - due).days, 0) if due else 0, "total": total,
                     "credited": so.credited.quantize(CENT), "paid": so.paid.quantize(CENT),
                     "open": (total - so.credited - so.paid).quantize(CENT)})
    rows.sort(key=lambda r: (r["due_date"] or date.max, r["so_number"]))
    total = sum((r["open"] for r in rows), Decimal("0")).quantize(CENT)
    advances = receipts.advances_total(db, tenant_id).quantize(CENT)
    return {"lines": rows, "total": total, "account_balance": finance.account_balance(db, tenant_id, "1100"),
            "advances": advances, "net": total - advances}
