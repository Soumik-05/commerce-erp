import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import fy_label, next_number
from app.core.types import MAX_DOC_TOTAL
from app.modules.catalog import service as catalog
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory
from app.modules.partners import service as partners

from .models import SalesOrder, Shipment, ShipmentLine, SOLine

CENT = Decimal("0.01")
log = logging.getLogger("erp.sales")


def create_so(db: Session, ctx: Ctx, customer_id: int, warehouse_id: int, lines: list[dict]):
    cust, wh = partners.get_partner(db, customer_id), inventory.get_warehouse(db, warehouse_id)
    if not cust or cust.tenant_id != ctx.tenant_id or cust.kind != "customer":
        raise DomainError(404, "Customer not found")
    if not wh or wh.tenant_id != ctx.tenant_id:
        raise DomainError(404, "Warehouse not found")
    catalog.ensure_items(db, ctx.tenant_id, [l["item_id"] for l in lines])
    if any(l["unit_price"] <= 0 for l in lines) and not identity.allowed(ctx.role, "*"):
        raise DomainError(422, "Zero-price lines need an admin")  # basic price control
    so = SalesOrder(tenant_id=ctx.tenant_id, customer_id=customer_id, warehouse_id=warehouse_id,
                    number=next_number(db, ctx.tenant_id, "SO"))
    for ln in lines:
        so.lines.append(SOLine(item_id=ln["item_id"], qty=ln["qty"], unit_price=ln["unit_price"]))
    raw_total = sum((l["qty"] * l["unit_price"] for l in lines), Decimal("0"))
    if raw_total * 2 > MAX_DOC_TOTAL:  # headroom for GST
        raise DomainError(422, "Order total is too large")
    so.net_total = raw_total.quantize(CENT)
    rate = identity.tenant_settings(db, ctx.tenant_id).gst_rate
    so.tax_total = (so.net_total * rate / 100).quantize(CENT)
    db.add(so)
    db.flush()
    audit(db, ctx, "sales_order", so.id, "create", {"net": str(so.net_total)})
    return so


def get_so(db: Session, ctx: Ctx, so_id: int, lock: bool = True) -> SalesOrder:
    q = select(SalesOrder).where(SalesOrder.id == so_id, SalesOrder.tenant_id == ctx.tenant_id)
    q = q.with_for_update() if lock else q
    so = db.scalar(q.execution_options(populate_existing=True))  # fresh row, locked until commit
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


def ship(db: Session, ctx: Ctx, so_id: int, posting_date: date | None = None):
    """Ships the whole order from its warehouse: one shipment document (roadmap 1.3)."""
    so = get_so(db, ctx, so_id)
    _move(so, "confirmed", "shipped")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    inventory.lock_balances(db, ctx.tenant_id, issues=[(ln.item_id, so.warehouse_id) for ln in so.lines])
    held = inventory.reserved_for(db, ctx.tenant_id, "SO", so.id)
    missing = [ln.id for ln in so.lines if held.get(ln.id) != ln.qty]
    if missing:   # only data written by hand: confirm and the 1.1 migration reserve every confirmed order
        log.warning("sales order %s of company %s cannot ship: reservation_missing on lines %s", so.id, ctx.tenant_id,
                    missing)
        raise DomainError(409, "This order's stock is not reserved", {"code": "reservation_missing", "line_ids": missing})
    inventory.unreserve(db, ctx, "SO", so.id, "CONSUME")   # frees exactly what the issues below take
    shipment = _post_shipment(db, ctx, so, so.warehouse_id, [(ln, ln.qty) for ln in so.lines], day)
    audit(db, ctx, "sales_order", so.id, "ship", {"shipment_id": shipment.id, "number": shipment.number,
          "cogs": str(shipment.value), "posting_date": day.isoformat()})
    return so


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
    so = get_so(db, ctx, so_id)
    _move(so, "shipped", "invoiced")
    day = finance.posting_date(db, ctx.tenant_id, posting_date, _postings(so.id))
    gross = so.net_total + so.tax_total
    finance.post_journal(db, ctx.tenant_id, "INVOICE", so.id, f"Invoice {so.number}",
                         [("1100", gross, 0), ("4000", 0, so.net_total), ("2100", 0, so.tax_total)], entry_date=day,
                         user_id=ctx.user_id)
    audit(db, ctx, "sales_order", so.id, "invoice", {"gross": str(gross), "posting_date": day.isoformat()})
    return so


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
    """Undoes the order's shipment: the stock comes back at the cost it left with, the COGS entry is reversed, and the
    order is confirmed again, its stock reserved again (it can ship again). Only before it is invoiced: an invoice needs
    a credit note (1.7)."""
    so = get_so(db, ctx, so_id)
    if so.status != "shipped":
        raise DomainError(409, f"Order is {so.status}, expected shipped")
    posted = _posted_shipments(db, ctx.tenant_id, so.id)
    if len(posted) != 1:   # only data written by hand: an order shipped whole has one shipment
        raise RuntimeError(f"sales order {so.id} has {len(posted)} posted shipments")
    _reverse(db, ctx, so, posted[0].id, reason, posting_date)
    so.status = "confirmed"
    return so


def _reverse(db: Session, ctx: Ctx, so: SalesOrder, shipment_id: int, reason: str, posting_date: date | None):
    """Reverses one posted shipment of the order (locked already): its movements come back at the value they left with,
    its entry is reversed, its quantities are reserved again at its warehouse (the stock that came back covers them)
    and no longer count as shipped."""
    shipment = db.scalar(select(Shipment).where(Shipment.tenant_id == ctx.tenant_id, Shipment.id == shipment_id,
                                                Shipment.so_id == so.id)
                         .with_for_update().execution_options(populate_existing=True))
    if shipment is None:
        raise DomainError(404, "Shipment not found")
    if shipment.status == "reversed":
        raise DomainError(409, "Already reversed")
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
