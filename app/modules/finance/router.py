from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service as finance

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/trial-balance")
def trial_balance(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    tb = finance.trial_balance(db, ctx.tenant_id)
    return out({"accounts": tb, "total_debit": sum(r["debit"] for r in tb),
                "total_credit": sum(r["credit"] for r in tb)})


@router.get("/profit-and-loss")
def pnl(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    return out(finance.profit_and_loss(db, ctx.tenant_id))
