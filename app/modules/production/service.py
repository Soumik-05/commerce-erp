from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit, create_audited
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import next_number
from app.modules.catalog import service as catalog
from app.modules.finance import service as finance
from app.modules.identity import service as identity
from app.modules.inventory import service as inventory

from .models import BOM, BOMLine, ProductionOrder


# ---- bills of materials
def bom_problem(db: Session, tenant_id: int, item_id: int, component_ids: list[int]) -> str | None:
    """Why a BOM for item_id with these components cannot be created: "missing" when an id is not one of this
    tenant's items, "invalid" when the item is not finished or is its own component; None when it can."""
    ids = [item_id] + component_ids
    found = catalog.items_by_ids(db, tenant_id, ids)
    if len(found) != len(set(ids)):
        return "missing"
    if found[item_id].kind != "finished" or item_id in component_ids:
        return "invalid"
    return None


def create_bom(db: Session, ctx: Ctx, item_id: int, output_qty: Decimal, lines: list[dict]) -> BOM | None:
    """None if the item already has a BOM (the transaction is rolled back)."""
    bom = BOM(tenant_id=ctx.tenant_id, item_id=item_id, output_qty=output_qty,
              lines=[BOMLine(component_id=l["component_id"], qty=l["qty"]) for l in lines])
    return create_audited(db, ctx, bom, "bom")


def bom_item_ids(db: Session, tenant_id: int) -> set:
    """Ids of the items that have a BOM."""
    return {b.item_id for b in db.scalars(select(BOM).where(BOM.tenant_id == tenant_id))}


def add_bom(db: Session, tenant_id: int, item_id: int, output_qty: Decimal, lines: list[tuple]) -> BOM:
    """lines = [(component_id, qty)]. Adds without flushing: the caller flushes (Excel import)."""
    bom = BOM(tenant_id=tenant_id, item_id=item_id, output_qty=output_qty,
              lines=[BOMLine(component_id=c, qty=q) for c, q in lines])
    db.add(bom)
    return bom


# ---- production orders
def requirements(db: Session, ctx: Ctx, order: ProductionOrder) -> list[dict]:
    """BOM explosion: what this order needs vs what is available (on hand - reserved for sales orders, roadmap 1.1)."""
    bom = db.scalar(select(BOM).where(BOM.tenant_id == ctx.tenant_id, BOM.item_id == order.item_id))
    if not bom:
        raise DomainError(409, "No BOM defined for this item")
    factor = order.qty / bom.output_qty
    out = []
    for ln in sorted(bom.lines, key=lambda l: l.component_id):
        need = (ln.qty * factor).quantize(Decimal("0.0001"))
        have, reserved = inventory.stock_at(db, ctx.tenant_id, ln.component_id, order.warehouse_id)
        out.append({"item_id": ln.component_id, "required": need, "on_hand": have, "reserved": reserved,
                    "available": have - reserved, "shortage": max(need - (have - reserved), Decimal("0"))})
    return out


def create_order(db: Session, ctx: Ctx, item_id: int, warehouse_id: int, qty: Decimal):
    item, wh = catalog.get_item(db, item_id), inventory.get_warehouse(db, warehouse_id)
    if not item or item.tenant_id != ctx.tenant_id or item.kind != "finished":
        raise DomainError(404, "Finished item not found")
    if not wh or wh.tenant_id != ctx.tenant_id:
        raise DomainError(404, "Warehouse not found")
    po = ProductionOrder(tenant_id=ctx.tenant_id, item_id=item_id, warehouse_id=warehouse_id,
                         qty=qty, number=next_number(db, ctx.tenant_id, "MO"))
    db.add(po)
    db.flush()
    audit(db, ctx, "production_order", po.id, "create")
    return po


def get_order(db: Session, ctx: Ctx, order_id: int, lock: bool = True) -> ProductionOrder:
    q = select(ProductionOrder).where(ProductionOrder.id == order_id,
                                      ProductionOrder.tenant_id == ctx.tenant_id)
    q = q.with_for_update() if lock else q
    o = db.scalar(q.execution_options(populate_existing=True))  # fresh row, locked until commit
    if not o:
        raise DomainError(404, "Production order not found")
    return o


def list_orders(db: Session, tenant_id: int, status: str | None, limit: int, offset: int):
    """Newest first."""
    q = select(ProductionOrder).where(ProductionOrder.tenant_id == tenant_id)
    if status:
        q = q.where(ProductionOrder.status == status)
    return db.scalars(q.order_by(ProductionOrder.id.desc()).limit(limit).offset(offset))


def find_order(db: Session, tenant_id: int, order_id: int) -> ProductionOrder:
    """For reading: no lock."""
    o = db.scalar(select(ProductionOrder).where(ProductionOrder.id == order_id, ProductionOrder.tenant_id == tenant_id))
    if not o:
        raise DomainError(404, "Production order not found")
    return o


def release(db: Session, ctx: Ctx, order_id: int):
    o = get_order(db, ctx, order_id)
    if o.status != "draft":
        raise DomainError(409, f"Cannot release an order in status {o.status}")
    requirements(db, ctx, o)  # validates BOM exists
    o.status = "released"
    audit(db, ctx, "production_order", o.id, "release")
    return o


def complete(db: Session, ctx: Ctx, order_id: int, posting_date: date | None = None):
    """Consume components at average cost, receive finished goods at the rolled-up cost."""
    o = get_order(db, ctx, order_id)
    if o.status != "released":
        raise DomainError(409, f"Cannot complete an order in status {o.status}")
    wh = o.warehouse_id
    day = finance.posting_date(db, ctx.tenant_id, posting_date)   # no journal entry (value stays in inventory)
    inventory.lock_balances(db, ctx.tenant_id, issues=[(r["item_id"], wh) for r in requirements(db, ctx, o)],
                            receipts=[(o.item_id, wh)])  # every stock row, one sorted pass, before any movement
    reqs = requirements(db, ctx, o)  # on hand read again under the locks
    short = [r for r in reqs if r["shortage"] > 0]
    if short:
        raise DomainError(409, "Material shortage", [
            {k: str(v) for k, v in r.items()} for r in short])
    cost = Decimal("0")
    for r in reqs:
        cost += inventory.issue(db, ctx, r["item_id"], o.warehouse_id, r["required"], "MO_CONSUME", o.id,
                                entry_date=day).value
    inventory.receive(db, ctx, o.item_id, o.warehouse_id, o.qty, cost / o.qty, "MO_OUTPUT", o.id,
                      total_value=cost, entry_date=day)  # exact: no value created or lost by rounding
    o.status, o.cost = "completed", cost
    audit(db, ctx, "production_order", o.id, "complete", {"cost": str(cost), "posting_date": day.isoformat()})
    return o


def reversible(db: Session, ctx: Ctx, orders) -> set[int]:
    """The ids of those completed orders whose completion this user may reverse (roadmap 1.11, the screens' button):
    posting.reverse and segregation of duties against who posted its movements, as reverse_completion checks."""
    if not identity.allowed(ctx.role, "posting.reverse"):
        return set()
    return {o.id for o in orders if o.status == "completed" and identity.can_reverse(
        ctx, {m.user_id for m in inventory.open_movements(db, ctx.tenant_id, ["MO_CONSUME", "MO_OUTPUT"], o.id)})}


def reverse_completion(db: Session, ctx: Ctx, order_id: int, reason: str, posting_date: date | None = None):
    """Undoes the order's completion: the components come back at the cost they left with, the finished goods go back
    out at the cost they came in with, and the order is released again (it can be completed again). Only if none of
    the finished goods have left that warehouse since, except by movements since reversed; otherwise 409."""
    o = get_order(db, ctx, order_id)
    if o.status != "completed":
        raise DomainError(409, f"Cannot reverse the completion of an order in status {o.status}")
    moves = inventory.open_movements(db, ctx.tenant_id, ["MO_CONSUME", "MO_OUTPUT"], o.id)
    identity.ensure_may_reverse(ctx, {m.user_id for m in moves})
    day = finance.posting_date(db, ctx.tenant_id, posting_date)   # no journal entry; stock keeps the date order
    inventory.reverse(db, ctx, [m.id for m in moves], entry_date=day)
    cost, o.status, o.cost = o.cost, "released", Decimal("0")
    audit(db, ctx, "production_order", o.id, "reverse_completion",
          {"reason": reason, "cost": str(cost), "posting_date": day.isoformat()})
    return o
