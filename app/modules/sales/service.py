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

from .models import Invoice, InvoiceLine, SalesOrder, Shipment, ShipmentLine, SOLine

CENT, Q4 = Decimal("0.01"), Decimal("0.0001")
log = logging.getLogger("erp.sales")


GSTIN_MISSING = "Set the company's GSTIN in company settings first"


def create_so(db: Session, ctx: Ctx, customer_id: int, warehouse_id: int, lines: list[dict],
              place_of_supply: str | None = None):
    """A draft order. GST (roadmap 1.4) is computed per line now and frozen: each item's rate and HSN code as they
    are, the company's state against the place of supply (place_of_supply: the ship-to state, default the customer's
    state) giving CGST + SGST or IGST (app.core.gst.line_tax); the order's amounts are the sums of its lines'. 409 when
    the company has no GSTIN yet; 422 without a place of supply."""
    cust, wh = partners.get_partner(db, customer_id), inventory.get_warehouse(db, warehouse_id)
    if not cust or cust.tenant_id != ctx.tenant_id or cust.kind != "customer":
        raise DomainError(404, "Customer not found")
    if not wh or wh.tenant_id != ctx.tenant_id:
        raise DomainError(404, "Warehouse not found")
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


def _postings(so_id: int) -> list[tuple[str, int]]:
    """The journal entries of a sales order: its postings, kept in date order."""
    return [("SO_SHIP", so_id), ("INVOICE", so_id), ("PAYMENT", so_id)]


def _move(so: SalesOrder, frm: str, to: str):
    if so.status != frm:
        raise DomainError(409, f"Order is {so.status}, expected {frm}")
    so.status = to


def _reservation(so: SalesOrder) -> list:
    """What a confirmed order holds (roadmap 1.1): each line's quantity at the order's warehouse."""
    return [inventory.ReservationLine(ln.id, ln.item_id, so.warehouse_id, ln.qty) for ln in so.lines]


def confirm(db: Session, ctx: Ctx, so_id: int):
    """Reserves the order's stock (roadmap 1.1): 409 "Insufficient stock" when a line is short of what is available
    (on hand - reserved), and the order stays a draft."""
    so = get_so(db, ctx, so_id)
    _move(so, "draft", "confirmed")
    inventory.reserve(db, ctx, "SO", so.id, _reservation(so))
    audit(db, ctx, "sales_order", so.id, "confirm")
    return so


def cancel(db: Session, ctx: Ctx, so_id: int, reason: str):
    """Cancels a draft or confirmed order (roadmap 1.2), the reason in the audit log; a confirmed order's stock
    reservation is released. Nothing was posted yet, so nothing is reversed. A shipped order is not cancelled: its goods
    come back by a return (1.7); a cancelled order takes no further step."""
    so = get_so(db, ctx, so_id)
    if so.status not in ("draft", "confirmed"):
        raise DomainError(409, f"Cannot cancel an order in status {so.status}")
    if so.status == "confirmed":
        inventory.unreserve(db, ctx, "SO", so.id, "RELEASE")
    so.status = "cancelled"
    audit(db, ctx, "sales_order", so.id, "cancel", {"reason": reason})
    return so


SHIPPABLE = ("confirmed", "partially_shipped")


def _shipped_status(so: SalesOrder) -> str:
    """Derived from the lines (roadmap 1.3): everything shipped, nothing shipped, or some."""
    if all(ln.shipped_qty == ln.qty for ln in so.lines):
        return "shipped"
    return "confirmed" if all(ln.shipped_qty == 0 for ln in so.lines) else "partially_shipped"


def ship(db: Session, ctx: Ctx, so_id: int, posting_date: date | None = None):
    """Ships everything still to ship, from the order's warehouse, as one shipment (a confirmed order whole, a partially
    shipped one its rest)."""
    so = get_so(db, ctx, so_id)
    _ensure_shippable(so)
    _ship(db, ctx, so, so.warehouse_id, [(ln, ln.qty - ln.shipped_qty) for ln in so.lines], posting_date)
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
    """The order is locked and shippable. Lock order: order, finance settings (posting_date), the stock rows of the
    shipment's lines in one sorted pass, then the number counter (in _post_shipment)."""
    lines = [(ln, qty) for ln, qty in lines if qty > 0]
    for ln, qty in lines:
        if ln.shipped_qty + qty > ln.qty:
            raise DomainError(409, "Shipment exceeds the quantity left to ship", {
                "line_id": ln.id, "ordered": str(ln.qty.quantize(Q4)), "shipped": str(ln.shipped_qty.quantize(Q4)),
                "to_ship": str((ln.qty - ln.shipped_qty).quantize(Q4))})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    inventory.lock_balances(db, ctx.tenant_id, issues=[(ln.item_id, wh_id) for ln, _ in lines])
    held = inventory.reserved_for(db, ctx.tenant_id, "SO", so.id)
    missing = [ln.id for ln in so.lines if held.get(ln.id, 0) != ln.qty - ln.shipped_qty]
    if missing:   # only data written by hand: confirm and the 1.1 migration reserve every confirmed order
        log.warning("sales order %s of company %s cannot ship: reservation_missing on lines %s", so.id, ctx.tenant_id,
                    missing)
        raise DomainError(409, "This order's stock is not reserved", {"code": "reservation_missing", "line_ids": missing})
    # frees exactly what the issues below take; the rest stays reserved for the order
    inventory.unreserve(db, ctx, "SO", so.id, "CONSUME",
                        [inventory.ReservationLine(ln.id, ln.item_id, wh_id, qty) for ln, qty in lines])
    shipment = _post_shipment(db, ctx, so, wh_id, lines, day)
    so.status = _shipped_status(so)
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
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    made = [_invoice_shipment(db, ctx, so, s, day) for s in _uninvoiced_shipments(db, ctx.tenant_id, so.id)]
    so.status = "paid" if so.paid == so.net_total + so.tax_total else "invoiced"
    audit(db, ctx, "sales_order", so.id, "invoice", {"invoices": [i.number for i in made],
          "gross": str(sum((i.total for i in made), Decimal("0"))), "posting_date": day.isoformat()})
    return so


ZERO = Decimal("0.00")
TAX_PARTS = ("cgst", "sgst", "igst")


def _uninvoiced_shipments(db: Session, tenant_id: int, so_id: int) -> list[Shipment]:
    """The order's posted shipments none of whose lines is on an invoice, oldest first."""
    billed = select(InvoiceLine.shipment_line_id).where(InvoiceLine.tenant_id == tenant_id)
    return [s for s in _posted_shipments(db, tenant_id, so_id)
            if not db.scalar(select(func.count()).select_from(ShipmentLine).where(
                ShipmentLine.tenant_id == tenant_id, ShipmentLine.shipment_id == s.id, ShipmentLine.id.in_(billed)))]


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
    return ln.qty - (getattr(ln, "cancelled_qty", None) or Decimal("0"))


def _invoice_lines(so: SalesOrder, shipment: Shipment, prev: dict, items: dict) -> list[InvoiceLine]:
    """The invoice lines of one shipment (roadmap 1.5). Per-line orders: each line taxed as its order line was (its
    frozen rate, the order's supply) on the shipped quantity; the invoice that completes an order line takes what is
    left of the line's amounts for its final quantity, so a line's invoices add up exactly to its frozen tax. Flat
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
            target = gst.split_tax(final_qty(ol), ol.unit_price, ol.gst_rate, so.supply)
            amounts = {"taxable": target.taxable - before["taxable"],
                       **{p: getattr(target, p) - before[p] for p in TAX_PARTS}}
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
    return inv


def invoices(db: Session, tenant_id: int, so_id: int) -> list[Invoice]:
    """The order's invoices, oldest first, lines loaded."""
    so = find_so(db, tenant_id, so_id)
    return list(db.scalars(select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.so_id == so.id)
                           .options(selectinload(Invoice.lines)).order_by(Invoice.id)))


def list_invoices(db: Session, tenant_id: int, customer_id: int | None, start: date | None, end: date | None,
                  limit: int, offset: int) -> list[tuple[Invoice, str]]:
    """The company's invoices, newest first, with their order's number: of one customer, dated start to end."""
    if start and end and start > end:
        raise DomainError(422, "The start date is after the end date")
    q = select(Invoice, SalesOrder.number).join(SalesOrder, (SalesOrder.tenant_id == Invoice.tenant_id)
                                                & (SalesOrder.id == Invoice.so_id)).where(Invoice.tenant_id == tenant_id)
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


def receive_payment(db: Session, ctx: Ctx, so_id: int, amount: Decimal, posting_date: date | None = None):
    so = get_so(db, ctx, so_id)
    if so.status != "invoiced":
        raise DomainError(409, "Only invoiced orders can be paid")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    due = so.net_total + so.tax_total - so.paid
    if amount <= 0 or amount > due:
        raise DomainError(409, "Payment must be positive and not exceed the amount due",
                          {"due": str(due)})
    finance.post_journal(db, ctx.tenant_id, "PAYMENT", so.id, f"Payment {so.number}",
                         [("1000", amount, 0), ("1100", 0, amount)], entry_date=day, user_id=ctx.user_id)
    so.paid += amount
    if so.paid == so.net_total + so.tax_total:
        so.status = "paid"
    audit(db, ctx, "sales_order", so.id, "payment", {"amount": str(amount), "posting_date": day.isoformat()})
    return so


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
    when no shipment stays posted. Only before the order is invoiced: an invoice needs a credit note (1.7)."""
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
    identity.ensure_may_reverse(ctx, {shipment.created_by})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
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
    so.status = _shipped_status(so)
    audit(db, ctx, "sales_order", so.id, "reverse_shipment", {"shipment_id": shipment.id, "number": shipment.number,
          "reason": reason, "value": str(value), "posting_date": day.isoformat()})
    return shipment


def payments(db: Session, tenant_id: int, so_id: int) -> list[dict]:
    """The order's customer payments, oldest first: id (its journal entry), posting_date, amount and reversed."""
    so = find_so(db, tenant_id, so_id)
    return [{k: p[k] for k in ("id", "posting_date", "amount", "reversed")}
            for p in finance.postings(db, tenant_id, "PAYMENT", so.id)]


def reverse_payment(db: Session, ctx: Ctx, so_id: int, payment_id: int, reason: str, posting_date: date | None = None):
    """Undoes one customer payment (a bounced cheque, a payment keyed against the wrong order): Dr Receivables /
    Cr Cash, the amount owed again; a paid order is invoiced again."""
    so = get_so(db, ctx, so_id)
    payment = next((p for p in finance.postings(db, ctx.tenant_id, "PAYMENT", so.id) if p["id"] == payment_id), None)
    if payment is None:
        raise DomainError(404, "Payment not found")
    if payment["reversed"]:
        raise DomainError(409, "Already reversed")
    identity.ensure_may_reverse(ctx, {payment["user_id"]})
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    finance.reverse_entry(db, ctx, payment_id, f"Reversal of payment {so.number}", entry_date=day)
    so.paid -= payment["amount"]
    if so.status == "paid":
        so.status = "invoiced"
    audit(db, ctx, "sales_order", so.id, "reverse_payment", {"payment_id": payment_id, "reason": reason,
          "amount": str(payment["amount"]), "posting_date": day.isoformat()})
    return so


def receivables(db: Session, tenant_id: int) -> dict:
    """Invoiced orders not fully paid: each with its invoice date (its invoice's posting date), due date (that plus the
    customer's payment terms), days overdue as of the company's today, total, paid and open. Most overdue first. Their
    total is the receivables account's balance, returned with it (account_balance)."""
    orders = db.scalars(select(SalesOrder).where(SalesOrder.tenant_id == tenant_id, SalesOrder.status == "invoiced")
                        .order_by(SalesOrder.id)).all()
    invoiced = finance.first_posting_dates(db, tenant_id, "INVOICE", [so.id for so in orders])
    customers = {p.id: p for p in partners.list_partners(db, tenant_id, "customer")}
    today = finance.today(db, tenant_id)
    rows = []
    for so in orders:
        total = (so.net_total + so.tax_total).quantize(CENT)
        if total - so.paid <= 0:
            continue
        customer, day = customers.get(so.customer_id), invoiced.get(so.id)
        due = day + timedelta(days=customer.payment_terms_days if customer else 30) if day else None
        rows.append({"so_id": so.id, "so_number": so.number, "customer_id": so.customer_id,
                     "customer": customer.name if customer else None, "invoice_date": day, "due_date": due,
                     "days_overdue": max((today - due).days, 0) if due else 0, "total": total,
                     "paid": so.paid.quantize(CENT), "open": (total - so.paid).quantize(CENT)})
    rows.sort(key=lambda r: (r["due_date"] or date.max, r["so_number"]))
    return {"lines": rows, "total": sum((r["open"] for r in rows), Decimal("0")).quantize(CENT),
            "account_balance": finance.account_balance(db, tenant_id, "1100")}
