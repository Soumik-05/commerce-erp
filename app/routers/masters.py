from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import require
from app.core.types import Qty
from app.modules.catalog import service as catalog
from ..models import BOM, BOMLine, Warehouse

router = APIRouter(tags=["master data"])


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


@router.post("/warehouses", status_code=201)
def create_warehouse(b: WarehouseIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = _create(db, ctx, Warehouse(tenant_id=ctx.tenant_id, **b.model_dump()), "warehouse")
    return {"id": o.id}


@router.post("/boms", status_code=201)
def create_bom(b: BOMIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    ids = [b.item_id] + [l.component_id for l in b.lines]
    found = catalog.items_by_ids(db, ctx.tenant_id, ids)
    if len(found) != len(set(ids)):
        raise HTTPException(404, "Item or component not found")
    if found[b.item_id].kind != "finished" or b.item_id in [l.component_id for l in b.lines]:
        raise HTTPException(422, "BOM must be for a finished item and cannot contain itself")
    bom = BOM(tenant_id=ctx.tenant_id, item_id=b.item_id, output_qty=b.output_qty,
              lines=[BOMLine(component_id=l.component_id, qty=l.qty) for l in b.lines])
    o = _create(db, ctx, bom, "bom")
    return {"id": o.id}


@router.get("/warehouses")
def list_warehouses(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    rows = db.scalars(select(Warehouse).where(Warehouse.tenant_id == ctx.tenant_id).order_by(Warehouse.code))
    return [{"id": w.id, "code": w.code, "name": w.name} for w in rows]
