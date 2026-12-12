from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import require
from app.core.http import out
from app.core.types import Price, Qty, QtyOrZero
from ..models import BOM, BOMLine, Item, Partner, Warehouse

router = APIRouter(tags=["master data"])


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(pattern="^(raw|finished)$")
    uom: str = Field(default="pcs", max_length=10)
    reorder_level: QtyOrZero = Decimal("0")
    sale_price: Price = Decimal("0")


class PartnerIn(BaseModel):
    kind: str = Field(pattern="^(vendor|customer)$")
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = Field(default=None, max_length=20)


class WarehouseIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=100)


class BOMLineIn(BaseModel):
    component_id: int
    qty: Qty


class BOMIn(BaseModel):
    item_id: int
    output_qty: Qty = Decimal("1")
    lines: list[BOMLineIn] = Field(min_length=1, max_length=100)


def _create(db, ctx, obj, entity):
    db.add(obj)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"{entity} already exists")
    audit(db, ctx, entity, obj.id, "create")
    db.commit()
    return obj


@router.post("/items", status_code=201)
def create_item(b: ItemIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = _create(db, ctx, Item(tenant_id=ctx.tenant_id, **b.model_dump()), "item")
    return {"id": o.id, "sku": o.sku}


@router.get("/items")
def list_items(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    rows = db.scalars(select(Item).where(Item.tenant_id == ctx.tenant_id).order_by(Item.sku))
    return out([{"id": i.id, "sku": i.sku, "name": i.name, "kind": i.kind, "uom": i.uom,
                 "reorder_level": i.reorder_level, "sale_price": i.sale_price} for i in rows])


@router.post("/partners", status_code=201)
def create_partner(b: PartnerIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = _create(db, ctx, Partner(tenant_id=ctx.tenant_id, **b.model_dump()), "partner")
    return {"id": o.id}


@router.post("/warehouses", status_code=201)
def create_warehouse(b: WarehouseIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = _create(db, ctx, Warehouse(tenant_id=ctx.tenant_id, **b.model_dump()), "warehouse")
    return {"id": o.id}


@router.post("/boms", status_code=201)
def create_bom(b: BOMIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    ids = [b.item_id] + [l.component_id for l in b.lines]
    found = {i.id: i for i in db.scalars(select(Item).where(Item.tenant_id == ctx.tenant_id, Item.id.in_(ids)))}
    if len(found) != len(set(ids)):
        raise HTTPException(404, "Item or component not found")
    if found[b.item_id].kind != "finished" or b.item_id in [l.component_id for l in b.lines]:
        raise HTTPException(422, "BOM must be for a finished item and cannot contain itself")
    bom = BOM(tenant_id=ctx.tenant_id, item_id=b.item_id, output_qty=b.output_qty,
              lines=[BOMLine(component_id=l.component_id, qty=l.qty) for l in b.lines])
    o = _create(db, ctx, bom, "bom")
    return {"id": o.id}


@router.get("/partners")
def list_partners(kind: str | None = Query(default=None, pattern="^(vendor|customer)$"),
                  ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    q = select(Partner).where(Partner.tenant_id == ctx.tenant_id)
    if kind:
        q = q.where(Partner.kind == kind)
    return [{"id": r.id, "kind": r.kind, "name": r.name, "gstin": r.gstin} for r in db.scalars(q.order_by(Partner.name))]


@router.get("/warehouses")
def list_warehouses(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    rows = db.scalars(select(Warehouse).where(Warehouse.tenant_id == ctx.tenant_id).order_by(Warehouse.code))
    return [{"id": w.id, "code": w.code, "name": w.name} for w in rows]
