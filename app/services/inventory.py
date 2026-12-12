"""Stock ledger with moving weighted-average cost. All stock changes go through here."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.errors import DomainError
from ..models import StockBalance, StockLedger

Q2 = Decimal("0.01")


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
