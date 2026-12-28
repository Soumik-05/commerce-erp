"""Warehouses and stock: ledger with moving weighted-average cost. All stock changes go through here; only this
module writes stock_balances and stock_ledger. A posting's movements are undone by reverse() (roadmap 0.2.6): new rows,
each the exact opposite of one movement, never a change to it. Stock can be reserved for a document's lines (roadmap
1.1, stock_reservations): available = on hand - reserved, and nothing takes reserved stock but the document holding it."""
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import event, exists, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased

from app.core.audit import audit, create_audited
from app.core.context import Ctx
from app.core.errors import DomainError
from app.modules.catalog import service as catalog

from .models import StockBalance, StockLedger, StockReservation, Warehouse

Q2 = Decimal("0.01")


class Movement(NamedTuple):
    """What receive() and issue() wrote: the value moved (a positive amount either way) and its stock_ledger row."""
    value: Decimal
    ledger_id: int


# ---- warehouses
def create_warehouse(db: Session, ctx: Ctx, fields: dict) -> Warehouse | None:
    """None if the code already exists (the transaction is rolled back)."""
    return create_audited(db, ctx, Warehouse(tenant_id=ctx.tenant_id, **fields), "warehouse")


def list_warehouses(db: Session, tenant_id: int):
    return db.scalars(select(Warehouse).where(Warehouse.tenant_id == tenant_id).order_by(Warehouse.code))


def get_warehouse(db: Session, warehouse_id: int) -> Warehouse | None:
    """By id, any tenant: the caller checks warehouse.tenant_id."""
    return db.get(Warehouse, warehouse_id)


def ensure_warehouse(db: Session, tenant_id: int, wh_id: int) -> None:
    wh = db.get(Warehouse, wh_id)
    if not wh or wh.tenant_id != tenant_id:
        raise DomainError(404, "Warehouse not found")


NOT_FOR_SALE = "This warehouse's stock is not for sale"


def ensure_sellable(db: Session, tenant_id: int, wh_id: int) -> None:
    """Before stock is reserved or shipped at a warehouse (roadmap 1.7): 404 another company's, 409 one whose stock is
    not for sale. Holds the warehouse row FOR SHARE until commit, so it cannot be made non-sellable meanwhile
    (update_warehouse waits, then sees the reservation). Lock order: the document, this, the finance settings, stock."""
    wh = db.scalar(select(Warehouse).where(Warehouse.id == wh_id, Warehouse.tenant_id == tenant_id)
                   .with_for_update(read=True).execution_options(populate_existing=True))
    if wh is None:
        raise DomainError(404, "Warehouse not found")
    if not wh.sellable:
        raise DomainError(409, NOT_FOR_SALE, {"warehouse_id": wh.id})


def update_warehouse(db: Session, ctx: Ctx, wh_id: int, changes: dict) -> Warehouse:
    """Changes a warehouse's name or whether its stock is for sale (master.write, roadmap 1.7), the row locked; audits
    the fields whose value changes. 404 another company's; 409 making it non-sellable while sales orders hold stock
    there (they release or ship it first), so no reservation ever sits in a warehouse whose stock is not for sale."""
    wh = db.scalar(select(Warehouse).where(Warehouse.id == wh_id, Warehouse.tenant_id == ctx.tenant_id)
                   .with_for_update().execution_options(populate_existing=True))
    if wh is None:
        raise DomainError(404, "Warehouse not found")
    if changes.get("sellable") is False and wh.sellable:
        holders = [r for r, in db.execute(
            select(StockReservation.ref_id).where(StockReservation.tenant_id == ctx.tenant_id,
                                                  StockReservation.warehouse_id == wh.id, StockReservation.ref_type == "SO")
            .group_by(StockReservation.ref_id).having(func.sum(StockReservation.qty_delta) > 0)
            .order_by(StockReservation.ref_id))]
        if holders:
            raise DomainError(409, "Orders hold stock in this warehouse", {"so_ids": holders})
    done = {}
    for field, value in changes.items():
        if getattr(wh, field) != value:
            done[field] = {"from": getattr(wh, field), "to": value}
            setattr(wh, field, value)
    if done:
        db.flush()
        audit(db, ctx, "warehouse", wh.id, "update", {"changes": done})
    return wh


def warehouses_by_code(db: Session, tenant_id: int) -> dict:
    return {w.code: w for w in db.scalars(select(Warehouse).where(Warehouse.tenant_id == tenant_id))}


def add_warehouse(db: Session, tenant_id: int, code: str, name: str) -> Warehouse:
    """Adds without flushing: the caller flushes once (Excel import). Its stock is for sale."""
    w = Warehouse(tenant_id=tenant_id, code=code, name=name, sellable=True)
    db.add(w)
    return w


# ---- stock movements
# One lock order for every stock movement (R7): a document locks every stock row it will touch, up front, in one
# pass sorted by (item_id, warehouse_id), with lock_balances(); issue() and receive() then work only on rows locked
# that way. Two documents can then wait on each other only in that order, never in a cycle, so they cannot deadlock.
# The order in which SQLAlchemy flushes the balance UPDATEs and ledger INSERTs below follows class and module names,
# not this code (R18): nothing may depend on it. Locks are taken explicitly here; flush where an order matters.
_LOCKED = "inventory.locked_stock_rows"  # Session.info: {(tenant_id, item_id, warehouse_id): StockBalance or None}


@event.listens_for(Session, "after_transaction_end")
def _forget_locks(session: Session, transaction) -> None:
    if transaction.parent is None:  # the outermost transaction ended, and its row locks with it
        session.info.pop(_LOCKED, None)


def _lock_row(db: Session, tenant_id: int, item_id: int, wh_id: int) -> StockBalance | None:
    return db.scalar(select(StockBalance).where(
        StockBalance.tenant_id == tenant_id, StockBalance.item_id == item_id, StockBalance.warehouse_id == wh_id)
        .with_for_update().execution_options(populate_existing=True))  # row lock on PostgreSQL, fresh values


def lock_balances(db: Session, tenant_id: int, issues=(), receipts=()) -> None:
    """Locks the stock rows of these (item_id, warehouse_id) pairs until the transaction ends, in one pass sorted
    by (item_id, warehouse_id). Call it once per document, before any issue() or receive(), with every row the
    document touches. A row to receive into is created at zero if missing; a missing row to issue from just means
    no stock. A later call in the same transaction may only add rows that sort after those already locked, or the
    single lock order would break."""
    locked = db.info.setdefault(_LOCKED, {})
    creates = {(tenant_id, item_id, wh_id) for item_id, wh_id in receipts}
    new = sorted(({(tenant_id, item_id, wh_id) for item_id, wh_id in issues} | creates) - locked.keys())
    if new and locked and new[0] < max(locked):
        raise RuntimeError("stock rows must be locked in one pass sorted by (item_id, warehouse_id)")
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    for key in new:
        bal = _lock_row(db, *key)
        if bal is None and key in creates:  # first receipt here; a concurrent first insert waits, then wins
            db.execute(insert(StockBalance).values(tenant_id=key[0], item_id=key[1], warehouse_id=key[2],
                                                   qty=Decimal("0"), value=Decimal("0")).on_conflict_do_nothing())
            bal = _lock_row(db, *key)
        locked[key] = bal


def _balance(db: Session, tenant_id: int, item_id: int, wh_id: int) -> StockBalance | None:
    locked = db.info.get(_LOCKED, {})
    if (tenant_id, item_id, wh_id) not in locked:
        raise RuntimeError("lock the stock rows with inventory.lock_balances() first (one sorted pass)")
    return locked[(tenant_id, item_id, wh_id)]


def _in_date_order(db: Session, tenant_id: int, item_id: int, wh_id: int, day: date) -> None:
    """An item's movements at a warehouse stay in date order, so its stock as of any date is a real point in its
    history (never negative, valued as it was). The row is locked, so no other movement of it can land meanwhile."""
    last = db.scalar(select(func.max(StockLedger.entry_date)).where(
        StockLedger.tenant_id == tenant_id, StockLedger.item_id == item_id, StockLedger.warehouse_id == wh_id))
    if last is not None and day < last:
        raise DomainError(409, "This item already moved at this warehouse on a later date",
                          {"item_id": item_id, "warehouse_id": wh_id, "last_movement_date": last.isoformat()})


def receive(db: Session, ctx: Ctx, item_id: int, wh_id: int, qty: Decimal,
            unit_cost: Decimal, ref_type: str, ref_id: int, total_value: Decimal | None = None, *,
            entry_date: date) -> Movement:
    if qty <= 0:
        raise DomainError(422, "Quantity must be positive")
    bal = _balance(db, ctx.tenant_id, item_id, wh_id)
    if bal is None:
        raise RuntimeError("a row to receive into must be passed to lock_balances() in receipts")
    _in_date_order(db, ctx.tenant_id, item_id, wh_id, entry_date)
    value = total_value if total_value is not None else (qty * unit_cost).quantize(Q2)
    bal.qty += qty
    bal.value += value
    row = StockLedger(tenant_id=ctx.tenant_id, item_id=item_id, warehouse_id=wh_id, qty_delta=qty, value_delta=value,
                      ref_type=ref_type, ref_id=ref_id, user_id=ctx.user_id, entry_date=entry_date)
    db.add(row)
    db.flush()
    return Movement(value, row.id)


def _available(bal: StockBalance | None) -> Decimal:
    return bal.qty - bal.reserved if bal else Decimal("0")


def issue(db: Session, ctx: Ctx, item_id: int, wh_id: int, qty: Decimal,
          ref_type: str, ref_id: int, *, entry_date: date) -> Movement:
    """Returns the cost value issued (positive) and the ledger row. Takes only available stock (on hand - reserved: a
    document shipping its own reservation consumes it first, unreserve()); raises 409 rather than taking more."""
    if qty <= 0:
        raise DomainError(422, "Quantity must be positive")
    bal = _balance(db, ctx.tenant_id, item_id, wh_id)
    _in_date_order(db, ctx.tenant_id, item_id, wh_id, entry_date)
    have = _available(bal)
    if have < qty:
        raise DomainError(409, "Insufficient stock",
                          {"item_id": item_id, "required": str(qty), "available": str(have)})
    cost = bal.value if qty == bal.qty else (bal.value / bal.qty * qty).quantize(Q2)
    bal.qty -= qty
    bal.value -= cost
    row = StockLedger(tenant_id=ctx.tenant_id, item_id=item_id, warehouse_id=wh_id, qty_delta=-qty, value_delta=-cost,
                      ref_type=ref_type, ref_id=ref_id, user_id=ctx.user_id, entry_date=entry_date)
    db.add(row)
    db.flush()
    return Movement(cost, row.id)


def _reversed():
    """Condition: the StockLedger row in the query has been reversed."""
    rev = aliased(StockLedger)
    return exists().where(rev.reverses_id == StockLedger.id)


def open_movements(db: Session, tenant_id: int, ref_types: Iterable[str], ref_id: int) -> list[StockLedger]:
    """A document's movements of these kinds that are neither reversals nor reversed, oldest first: what its postings
    moved that no reversal has undone."""
    return list(db.scalars(select(StockLedger).where(
        StockLedger.tenant_id == tenant_id, StockLedger.ref_type.in_(list(ref_types)), StockLedger.ref_id == ref_id,
        StockLedger.reverses_id.is_(None), ~_reversed()).order_by(StockLedger.id)))


def _used_since(db: Session, row: StockLedger) -> bool:
    """Whether some of row's item has left row's warehouse since row, shipped, consumed or otherwise issued at average
    cost, by a movement that has not been reversed. Movement ids grow in the order an item moves at a warehouse: each
    movement holds the stock row's lock when it is written."""
    return bool(db.scalar(select(exists().where(
        StockLedger.tenant_id == row.tenant_id, StockLedger.item_id == row.item_id,
        StockLedger.warehouse_id == row.warehouse_id, StockLedger.id > row.id, StockLedger.qty_delta < 0,
        StockLedger.reverses_id.is_(None), ~_reversed()))))


def reverse(db: Session, ctx: Ctx, movement_ids: list[int], *, entry_date: date) -> Decimal:
    """Posts the exact opposite of these movements of the company (each one a posting's, not a reversal), dated
    entry_date, each linked to the movement it reverses; returns the value the reversal moved (positive when stock comes
    back). Locks every stock row it touches itself, in one sorted pass, so call it after the document and the finance
    settings are locked and before any other stock movement. 409 "Already reversed" if one has been.

    Stock that comes back (a shipment or a consumption reversed) returns at the value it left with. Stock taken back out
    (a receipt or a production output reversed) goes at the value it came in with, and only if none of that item has
    left that warehouse since, except by movements since reversed: then stock, its value and the item's average cost end
    exactly as if the movement had never been posted. Otherwise 409, as the stock may have been used (a return to the
    vendor, roadmap phase 1, corrects that). Nor does it take stock reserved for documents (roadmap 1.1): 409."""
    rows = db.scalars(select(StockLedger).where(StockLedger.tenant_id == ctx.tenant_id, StockLedger.id.in_(movement_ids))
                      .order_by(StockLedger.id).execution_options(populate_existing=True)).all()
    if not rows or len(rows) != len(set(movement_ids)) or any(r.reverses_id is not None for r in rows):
        raise RuntimeError("reverse() takes ids of the company's own stock movements, none of them a reversal")
    if db.scalar(select(exists().where(StockLedger.reverses_id.in_(movement_ids)))):
        raise DomainError(409, "Already reversed")
    lock_balances(db, ctx.tenant_id, issues=[(r.item_id, r.warehouse_id) for r in rows if r.qty_delta > 0],
                  receipts=[(r.item_id, r.warehouse_id) for r in rows if r.qty_delta < 0])
    moved = Decimal("0")
    for r in sorted(rows, key=lambda r: (r.item_id, r.warehouse_id, r.id)):  # rows locked above; ledger in item order
        bal = _balance(db, ctx.tenant_id, r.item_id, r.warehouse_id)
        _in_date_order(db, ctx.tenant_id, r.item_id, r.warehouse_id, entry_date)
        qty, value = bal.qty - r.qty_delta, bal.value - r.value_delta
        if r.qty_delta > 0 and (_used_since(db, r) or qty < 0 or value < 0 or (qty == 0 and value != 0)):
            raise DomainError(409, "Stock from this posting may already have been used",
                              {"item_id": r.item_id, "warehouse_id": r.warehouse_id})
        if qty < bal.reserved:
            raise DomainError(409, "Stock from this posting is reserved for sales orders",
                              {"item_id": r.item_id, "warehouse_id": r.warehouse_id, "reserved": str(bal.reserved),
                               "on_hand_after": str(qty)})
        bal.qty, bal.value = qty, value
        db.add(StockLedger(tenant_id=ctx.tenant_id, item_id=r.item_id, warehouse_id=r.warehouse_id,
                           qty_delta=-r.qty_delta, value_delta=-r.value_delta, ref_type=r.ref_type, ref_id=r.ref_id,
                           user_id=ctx.user_id, entry_date=entry_date, reverses_id=r.id))
        moved -= r.value_delta
    return moved


# ---- reservations (roadmap 1.1): stock held for a document's lines. Each function works on stock rows locked by
# lock_balances() in the one sorted pass (it locks them itself, which adds nothing to rows its caller locked already).
class ReservationLine(NamedTuple):
    line_id: int
    item_id: int
    warehouse_id: int
    qty: Decimal


def reserve(db: Session, ctx: Ctx, ref_type: str, ref_id: int, lines: Iterable[ReservationLine]) -> None:
    """Reserves each line's qty at its warehouse, out of what is available there (on hand - reserved); 409
    "Insufficient stock" for the first line, in (item, warehouse) order, that is short. Call it with the document row
    locked."""
    lines = sorted(lines, key=lambda ln: (ln.item_id, ln.warehouse_id, ln.line_id))
    lock_balances(db, ctx.tenant_id, issues=[(ln.item_id, ln.warehouse_id) for ln in lines])
    for ln in lines:
        if ln.qty <= 0:
            raise DomainError(422, "Quantity must be positive")
        bal = _balance(db, ctx.tenant_id, ln.item_id, ln.warehouse_id)
        free = _available(bal)
        if free < ln.qty:
            raise DomainError(409, "Insufficient stock", {"item_id": ln.item_id, "warehouse_id": ln.warehouse_id,
                                                          "required": str(ln.qty), "available": str(free)})
        bal.reserved += ln.qty
        db.add(StockReservation(tenant_id=ctx.tenant_id, item_id=ln.item_id, warehouse_id=ln.warehouse_id,
                                qty_delta=ln.qty, kind="RESERVE", ref_type=ref_type, ref_id=ref_id, line_id=ln.line_id,
                                user_id=ctx.user_id))
    db.flush()


def _held(db: Session, tenant_id: int, ref_type: str, ref_id: int) -> list[ReservationLine]:
    """The document's lines that hold stock now, with what each holds."""
    rows = db.execute(select(StockReservation.line_id, StockReservation.item_id, StockReservation.warehouse_id,
                             func.sum(StockReservation.qty_delta))
                      .where(StockReservation.tenant_id == tenant_id, StockReservation.ref_type == ref_type,
                             StockReservation.ref_id == ref_id)
                      .group_by(StockReservation.line_id, StockReservation.item_id, StockReservation.warehouse_id))
    return [ReservationLine(*r) for r in rows if r[3] > 0]


def reserved_for(db: Session, tenant_id: int, ref_type: str, ref_id: int) -> dict[int, Decimal]:
    """{line_id: qty it holds} for the document's lines that hold stock."""
    held: dict[int, Decimal] = {}
    for ln in _held(db, tenant_id, ref_type, ref_id):
        held[ln.line_id] = held.get(ln.line_id, Decimal("0")) + ln.qty
    return held


def unreserve(db: Session, ctx: Ctx, ref_type: str, ref_id: int, kind: str,
              lines: Iterable[ReservationLine] | None = None) -> None:
    """Gives up stock the document holds: RELEASE (it no longer needs it) or CONSUME (it is shipping it: call this
    before issue(), so the issue takes the stock this frees). lines None: everything it holds; otherwise exactly these
    quantities (a partial shipment, roadmap 1.3), each at most what its line holds at that warehouse (RuntimeError
    otherwise: the caller checks first). Call it with the document row locked."""
    if kind not in ("RELEASE", "CONSUME"):
        raise RuntimeError("unreserve() releases or consumes")
    held = _held(db, ctx.tenant_id, ref_type, ref_id)
    if lines is not None:
        have = {(ln.line_id, ln.item_id, ln.warehouse_id): ln.qty for ln in held}
        held = [ln for ln in lines if ln.qty > 0]
        if any(have.get((ln.line_id, ln.item_id, ln.warehouse_id), 0) < ln.qty for ln in held):
            raise RuntimeError(f"{ref_type} {ref_id} does not hold what unreserve() was asked to take")
    held = sorted(held, key=lambda ln: (ln.item_id, ln.warehouse_id, ln.line_id))
    lock_balances(db, ctx.tenant_id, issues=[(ln.item_id, ln.warehouse_id) for ln in held])
    for ln in held:
        _balance(db, ctx.tenant_id, ln.item_id, ln.warehouse_id).reserved -= ln.qty
        db.add(StockReservation(tenant_id=ctx.tenant_id, item_id=ln.item_id, warehouse_id=ln.warehouse_id,
                                qty_delta=-ln.qty, kind=kind, ref_type=ref_type, ref_id=ref_id, line_id=ln.line_id,
                                user_id=ctx.user_id))
    db.flush()


def stock_at(db: Session, tenant_id: int, item_id: int, wh_id: int) -> tuple[Decimal, Decimal]:
    """(on hand, reserved) of an item at a warehouse."""
    row = db.execute(select(StockBalance.qty, StockBalance.reserved).where(
        StockBalance.tenant_id == tenant_id, StockBalance.item_id == item_id, StockBalance.warehouse_id == wh_id)).first()
    return (row[0], row[1]) if row else (Decimal("0"), Decimal("0"))


# ---- reads for reports and other modules
def ledger_value(db: Session, tenant_id: int, ref_type: str, ref_id: int) -> Decimal:
    """Total value_delta of one document's ledger rows."""
    v = db.scalar(select(func.coalesce(func.sum(StockLedger.value_delta), 0)).where(
        StockLedger.tenant_id == tenant_id, StockLedger.ref_type == ref_type,
        StockLedger.ref_id == ref_id))
    return Decimal(str(v))


def opening_stock_state(db: Session, tenant_id: int) -> tuple[dict, set]:
    """For the opening-stock import: {(item_id, warehouse_id): opening qty}, and the (item_id, warehouse_id)
    pairs that already have other movements."""
    opening = {(r[0], r[1]): r[2] for r in db.execute(
        select(StockLedger.item_id, StockLedger.warehouse_id, func.sum(StockLedger.qty_delta))
        .where(StockLedger.tenant_id == tenant_id, StockLedger.ref_type == "OPENING")
        .group_by(StockLedger.item_id, StockLedger.warehouse_id))}
    other = {(r[0], r[1]) for r in db.execute(
        select(StockLedger.item_id, StockLedger.warehouse_id)
        .where(StockLedger.tenant_id == tenant_id, StockLedger.ref_type != "OPENING").distinct())}
    return opening, other


def stock_value_as_of(db: Session, tenant_id: int, as_of: date) -> Decimal:
    """The stock valuation at the end of a day: the value of the movements dated on or before it."""
    v = db.scalar(select(func.coalesce(func.sum(StockLedger.value_delta), 0)).where(
        StockLedger.tenant_id == tenant_id, StockLedger.entry_date <= as_of))
    return Decimal(str(v))


def stock_value_total(db: Session, tenant_id: int) -> Decimal:
    return Decimal(str(db.scalar(select(func.coalesce(func.sum(StockBalance.value), 0)).where(StockBalance.tenant_id == tenant_id))))


def value_by_warehouse(db: Session, tenant_id: int) -> list[dict]:
    return [{"warehouse": c, "items": n, "qty": str(q), "value": str(v)} for c, n, q, v in db.execute(
        select(Warehouse.code, func.count(StockBalance.id), func.coalesce(func.sum(StockBalance.qty), 0),
               func.coalesce(func.sum(StockBalance.value), 0)).join(StockBalance, StockBalance.warehouse_id == Warehouse.id)
        .where(Warehouse.tenant_id == tenant_id).group_by(Warehouse.code).order_by(Warehouse.code))]


def stock_report(db: Session, tenant_id: int) -> list:
    """(item_id, sku, name, reorder_level, qty, reserved, value) per item of the tenant, ordered by sku: catalog's
    items outer-joined to the balances, in one statement."""
    items = catalog.items_selectable(tenant_id)
    return db.execute(
        items.add_columns(func.coalesce(func.sum(StockBalance.qty), 0), func.coalesce(func.sum(StockBalance.reserved), 0),
                          func.coalesce(func.sum(StockBalance.value), 0))
        .outerjoin(StockBalance, catalog.item_join(StockBalance.item_id, StockBalance.tenant_id))
        .group_by(items.selected_columns.id)).all()


def reconcile(db: Session, tenant_id: int) -> dict:
    """Balances must equal the sum of the append-only ledger, and their reserved totals the sum of the reservations."""
    led = {(r[0], r[1]): (r[2], r[3]) for r in db.execute(
        select(StockLedger.item_id, StockLedger.warehouse_id, func.sum(StockLedger.qty_delta),
               func.sum(StockLedger.value_delta)).where(StockLedger.tenant_id == tenant_id)
        .group_by(StockLedger.item_id, StockLedger.warehouse_id))}
    held = {(r[0], r[1]): r[2] for r in db.execute(
        select(StockReservation.item_id, StockReservation.warehouse_id, func.sum(StockReservation.qty_delta))
        .where(StockReservation.tenant_id == tenant_id)
        .group_by(StockReservation.item_id, StockReservation.warehouse_id))}
    bad, seen = [], set()
    for b in db.scalars(select(StockBalance).where(StockBalance.tenant_id == tenant_id)):
        q, v = led.get((b.item_id, b.warehouse_id), (0, 0))
        seen.add((b.item_id, b.warehouse_id))
        if b.qty != q or b.value != v or b.reserved != held.get((b.item_id, b.warehouse_id), 0):
            bad.append({"item_id": b.item_id, "warehouse_id": b.warehouse_id})
    bad += [{"item_id": i, "warehouse_id": w} for (i, w), q in sorted(held.items()) if (i, w) not in seen and q != 0]
    return {"consistent": not bad, "mismatches": bad}
