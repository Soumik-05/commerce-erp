from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, require
from ..models import AuditLog, Item, StockBalance, StockLedger
from ..services import finance
from .common import out

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/stock")
def stock(ctx: Ctx = Depends(require("inventory.read")), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Item.id, Item.sku, Item.name, Item.reorder_level,
               func.coalesce(func.sum(StockBalance.qty), 0), func.coalesce(func.sum(StockBalance.value), 0))
        .outerjoin(StockBalance, (StockBalance.item_id == Item.id) & (StockBalance.tenant_id == Item.tenant_id))
        .where(Item.tenant_id == ctx.tenant_id).group_by(Item.id).order_by(Item.sku)).all()
    return out([{"item_id": i, "sku": s, "name": n, "reorder_level": r, "qty": q, "value": v,
                 "below_reorder": q < r} for i, s, n, r, q, v in rows])


@router.get("/shortages")
def shortages(ctx: Ctx = Depends(require("inventory.read")), db: Session = Depends(get_db)):
    return [r for r in stock(ctx, db) if r["below_reorder"]]


@router.get("/trial-balance")
def trial_balance(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    tb = finance.trial_balance(db, ctx.tenant_id)
    return out({"accounts": tb, "total_debit": sum(r["debit"] for r in tb),
                "total_credit": sum(r["credit"] for r in tb)})


@router.get("/profit-and-loss")
def pnl(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    return out(finance.profit_and_loss(db, ctx.tenant_id))


@router.get("/stock-ledger/reconcile")
def reconcile(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Integrity check: balances must equal the sum of the append-only ledger."""
    led = {(r[0], r[1]): (r[2], r[3]) for r in db.execute(
        select(StockLedger.item_id, StockLedger.warehouse_id, func.sum(StockLedger.qty_delta),
               func.sum(StockLedger.value_delta)).where(StockLedger.tenant_id == ctx.tenant_id)
        .group_by(StockLedger.item_id, StockLedger.warehouse_id))}
    bad = []
    for b in db.scalars(select(StockBalance).where(StockBalance.tenant_id == ctx.tenant_id)):
        q, v = led.get((b.item_id, b.warehouse_id), (0, 0))
        if b.qty != q or b.value != v:
            bad.append({"item_id": b.item_id, "warehouse_id": b.warehouse_id})
    return {"consistent": not bad, "mismatches": bad}


@router.get("/audit")
def audit_log(limit: int = Query(50, le=500), ctx: Ctx = Depends(require("users.write")),
              db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditLog).where(AuditLog.tenant_id == ctx.tenant_id)
                      .order_by(AuditLog.id.desc()).limit(limit))
    return out([{"id": a.id, "user_id": a.user_id, "entity": a.entity, "entity_id": a.entity_id,
                 "action": a.action, "detail": a.detail, "at": a.created_at} for a in rows])
