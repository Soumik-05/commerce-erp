"""Warehouses and stock: ledger with moving weighted-average cost. All stock changes go through here; only this
module writes stock_balances and stock_ledger."""
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import create_audited
from app.core.context import Ctx
from app.core.errors import DomainError
from app.modules.catalog import service as catalog

from .models import StockBalance, StockLedger, Warehouse

Q2 = Decimal("0.01")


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


def warehouses_by_code(db: Session, tenant_id: int) -> dict:
    return {w.code: w for w in db.scalars(select(Warehouse).where(Warehouse.tenant_id == tenant_id))}


def add_warehouse(db: Session, tenant_id: int, code: str, name: str) -> Warehouse:
    """Adds without flushing: the caller flushes once (Excel import)."""
    w = Warehouse(tenant_id=tenant_id, code=code, name=name)
    db.add(w)
    return w


# ---- stock movements
def _balance(db: Session, tenant_id: int, item_id: int, wh_id: int, create: bool):
    bal = db.scalar(select(StockBalance).where(
        StockBalance.tenant_id == tenant_id, StockBalance.item_id == item_id,
        StockBalance.warehouse_id == wh_id).with_for_update())  # row lock on PostgreSQL
    if bal is None and create:
        bal = StockBalance(tenant_id=tenant_id, item_id=item_id, warehouse_id=wh_id,
                           qty=Decimal("0"), value=Decimal("0"))
        db.add(bal)
        db.flush()  # a concurrent first insert hits the unique constraint and is retried by the client
    return bal


def receive(db: Session, ctx: Ctx, item_id: int, wh_id: int, qty: Decimal,
            unit_cost: Decimal, ref_type: str, ref_id: int, total_value: Decimal | None = None) -> Decimal:
    if qty <= 0:
        raise DomainError(422, "Quantity must be positive")
    bal = _balance(db, ctx.tenant_id, item_id, wh_id, create=True)
    value = total_value if total_value is not None else (qty * unit_cost).quantize(Q2)
    bal.qty += qty
    bal.value += value
    db.add(StockLedger(tenant_id=ctx.tenant_id, item_id=item_id, warehouse_id=wh_id,
                       qty_delta=qty, value_delta=value, ref_type=ref_type, ref_id=ref_id,
                       user_id=ctx.user_id))
    return value


def issue(db: Session, ctx: Ctx, item_id: int, wh_id: int, qty: Decimal,
          ref_type: str, ref_id: int) -> Decimal:
    """Returns the cost value issued. Raises 409 rather than going negative."""
    if qty <= 0:
        raise DomainError(422, "Quantity must be positive")
    bal = _balance(db, ctx.tenant_id, item_id, wh_id, create=False)
    have = bal.qty if bal else Decimal("0")
    if have < qty:
        raise DomainError(409, "Insufficient stock",
                          {"item_id": item_id, "required": str(qty), "available": str(have)})
    cost = bal.value if qty == bal.qty else (bal.value / bal.qty * qty).quantize(Q2)
    bal.qty -= qty
    bal.value -= cost
    db.add(StockLedger(tenant_id=ctx.tenant_id, item_id=item_id, warehouse_id=wh_id,
                       qty_delta=-qty, value_delta=-cost, ref_type=ref_type, ref_id=ref_id,
                       user_id=ctx.user_id))
    return cost


def on_hand(db: Session, tenant_id: int, item_id: int, wh_id: int | None = None) -> Decimal:
    q = select(StockBalance.qty).where(StockBalance.tenant_id == tenant_id,
                                       StockBalance.item_id == item_id)
    if wh_id:
        q = q.where(StockBalance.warehouse_id == wh_id)
    return sum(db.scalars(q), Decimal("0"))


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


def stock_value_total(db: Session, tenant_id: int) -> Decimal:
    return Decimal(str(db.scalar(select(func.coalesce(func.sum(StockBalance.value), 0)).where(StockBalance.tenant_id == tenant_id))))


def value_by_warehouse(db: Session, tenant_id: int) -> list[dict]:
    return [{"warehouse": c, "items": n, "qty": str(q), "value": str(v)} for c, n, q, v in db.execute(
        select(Warehouse.code, func.count(StockBalance.id), func.coalesce(func.sum(StockBalance.qty), 0),
               func.coalesce(func.sum(StockBalance.value), 0)).join(StockBalance, StockBalance.warehouse_id == Warehouse.id)
        .where(Warehouse.tenant_id == tenant_id).group_by(Warehouse.code).order_by(Warehouse.code))]


def stock_report(db: Session, tenant_id: int) -> list:
    """(item_id, sku, name, reorder_level, qty, value) per item of the tenant, ordered by sku: catalog's items
    outer-joined to the balances, in one statement."""
    items = catalog.items_selectable(tenant_id)
    return db.execute(
        items.add_columns(func.coalesce(func.sum(StockBalance.qty), 0), func.coalesce(func.sum(StockBalance.value), 0))
        .outerjoin(StockBalance, catalog.item_join(StockBalance.item_id, StockBalance.tenant_id))
        .group_by(items.selected_columns.id)).all()


def reconcile(db: Session, tenant_id: int) -> dict:
    """Balances must equal the sum of the append-only ledger."""
    led = {(r[0], r[1]): (r[2], r[3]) for r in db.execute(
        select(StockLedger.item_id, StockLedger.warehouse_id, func.sum(StockLedger.qty_delta),
               func.sum(StockLedger.value_delta)).where(StockLedger.tenant_id == tenant_id)
        .group_by(StockLedger.item_id, StockLedger.warehouse_id))}
    bad = []
    for b in db.scalars(select(StockBalance).where(StockBalance.tenant_id == tenant_id)):
        q, v = led.get((b.item_id, b.warehouse_id), (0, 0))
        if b.qty != q or b.value != v:
            bad.append({"item_id": b.item_id, "warehouse_id": b.warehouse_id})
    return {"consistent": not bad, "mismatches": bad}
