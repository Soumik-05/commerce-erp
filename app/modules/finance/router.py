from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service as finance

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/trial-balance")
def trial_balance(as_of: date | None = None, ctx: Ctx = Depends(require("reports.read")),
                  db: Session = Depends(get_db)):
    """as_of: only entries dated on or before it (YYYY-MM-DD)."""
    tb = finance.trial_balance(db, ctx.tenant_id, as_of)
    return out({"accounts": tb, "total_debit": sum(r["debit"] for r in tb),
                "total_credit": sum(r["credit"] for r in tb)})


@router.get("/profit-and-loss")
def pnl(as_of: date | None = None, ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """as_of: only entries dated on or before it (YYYY-MM-DD)."""
    return out(finance.profit_and_loss(db, ctx.tenant_id, as_of))
