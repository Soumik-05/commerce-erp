from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service
from .schemas import ItemIn, ItemPatch

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)
CENT, Q4 = Decimal("0.01"), Decimal("0.0001")


@router.post("/items", status_code=201)
def create_item(b: ItemIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = service.create_item(db, ctx, b.model_dump())
    if o is None:
        raise HTTPException(409, "item already exists")
    return {"id": o.id, "sku": o.sku}


def item_dict(i) -> dict:
    """An item; gst_rate and hsn_code (roadmap 1.4): what new documents charge and copy."""
    return {"id": i.id, "sku": i.sku, "name": i.name, "kind": i.kind, "uom": i.uom,
            "reorder_level": i.reorder_level.quantize(Q4), "sale_price": i.sale_price.quantize(CENT),
            "gst_rate": i.gst_rate.quantize(CENT), "hsn_code": i.hsn_code}   # at the columns' scale, also when just set


@router.get("/items")
def list_items(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    return out([item_dict(i) for i in service.list_items(db, ctx.tenant_id)])


@router.patch("/items/{item_id}")
def update_item(item_id: int, b: ItemPatch, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    """Changes the fields given, audited (roadmap 1.4: the GST rate and HSN code; existing documents keep theirs)."""
    item = service.update_item(db, ctx, item_id, b.model_dump(exclude_unset=True))
    db.commit()
    return out(item_dict(item))
