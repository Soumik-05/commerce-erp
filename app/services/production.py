from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.core.numbering import next_number
from app.modules.catalog import service as catalog
from app.modules.inventory import service as inventory
from ..models import BOM, ProductionOrder


def requirements(db: Session, ctx: Ctx, order: ProductionOrder) -> list[dict]:
    """BOM explosion: what this order needs vs what is on hand."""
    bom = db.scalar(select(BOM).where(BOM.tenant_id == ctx.tenant_id, BOM.item_id == order.item_id))
    if not bom:
        raise DomainError(409, "No BOM defined for this item")
    factor = order.qty / bom.output_qty
    out = []
    for ln in sorted(bom.lines, key=lambda l: l.component_id):
        need = (ln.qty * factor).quantize(Decimal("0.0001"))
        have = inventory.on_hand(db, ctx.tenant_id, ln.component_id, order.warehouse_id)
        out.append({"item_id": ln.component_id, "required": need, "on_hand": have,
                    "shortage": max(need - have, Decimal("0"))})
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


def release(db: Session, ctx: Ctx, order_id: int):
    o = get_order(db, ctx, order_id)
    if o.status != "draft":
        raise DomainError(409, f"Cannot release an order in status {o.status}")
    requirements(db, ctx, o)  # validates BOM exists
    o.status = "released"
    audit(db, ctx, "production_order", o.id, "release")
    return o


def complete(db: Session, ctx: Ctx, order_id: int):
    """Consume components at average cost, receive finished goods at the rolled-up cost."""
    o = get_order(db, ctx, order_id)
    if o.status != "released":
        raise DomainError(409, f"Cannot complete an order in status {o.status}")
    reqs = requirements(db, ctx, o)
    short = [r for r in reqs if r["shortage"] > 0]
    if short:
        raise DomainError(409, "Material shortage", [
            {k: str(v) for k, v in r.items()} for r in short])
    cost = Decimal("0")
    for r in reqs:  # sorted by item id: consistent lock order avoids deadlocks
        cost += inventory.issue(db, ctx, r["item_id"], o.warehouse_id, r["required"], "MO_CONSUME", o.id)
    inventory.receive(db, ctx, o.item_id, o.warehouse_id, o.qty, cost / o.qty, "MO_OUTPUT", o.id,
                      total_value=cost)  # exact: no value created or lost by rounding
    o.status, o.cost = "completed", cost
    audit(db, ctx, "production_order", o.id, "complete", {"cost": str(cost)})
    return o
