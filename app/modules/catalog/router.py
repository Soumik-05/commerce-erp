from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service
from .schemas import ItemIn

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)


@router.post("/items", status_code=201)
def create_item(b: ItemIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = service.create_item(db, ctx, b.model_dump())
    if o is None:
        raise HTTPException(409, "item already exists")
    return {"id": o.id, "sku": o.sku}


@router.get("/items")
def list_items(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    rows = service.list_items(db, ctx.tenant_id)
    return out([{"id": i.id, "sku": i.sku, "name": i.name, "kind": i.kind, "uom": i.uom,
                 "reorder_level": i.reorder_level, "sale_price": i.sale_price} for i in rows])
