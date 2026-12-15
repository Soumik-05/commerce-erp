from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service
from .schemas import WarehouseIn

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)
reports = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.post("/warehouses", status_code=201)
def create_warehouse(b: WarehouseIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = service.create_warehouse(db, ctx, b.model_dump())
    if o is None:
        raise HTTPException(409, "warehouse already exists")
    return {"id": o.id}


@router.get("/warehouses")
def list_warehouses(ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    return [{"id": w.id, "code": w.code, "name": w.name} for w in service.list_warehouses(db, ctx.tenant_id)]


@reports.get("/stock")
def stock(ctx: Ctx = Depends(require("inventory.read")), db: Session = Depends(get_db)):
    """qty is on hand; available = qty - reserved (roadmap 1.1), and an item is below its reorder level on available."""
    rows = service.stock_report(db, ctx.tenant_id)
    return out([{"item_id": i, "sku": s, "name": n, "reorder_level": r, "qty": q, "reserved": h, "available": q - h,
                 "value": v, "below_reorder": q - h < r} for i, s, n, r, q, h, v in rows])


@reports.get("/shortages")
def shortages(ctx: Ctx = Depends(require("inventory.read")), db: Session = Depends(get_db)):
    return [r for r in stock(ctx, db) if r["below_reorder"]]


@reports.get("/stock-ledger/reconcile")
def reconcile(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Integrity check: balances must equal the sum of the append-only ledger."""
    return service.reconcile(db, ctx.tenant_id)
