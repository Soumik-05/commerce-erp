from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run

from . import service as finance
from .schemas import ReopenIn

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)
periods = APIRouter(prefix="/periods", tags=["periods"], route_class=AuthFirstRoute)
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"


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


@router.get("/journals")
def journals(start: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
             ref_type: Annotated[str | None, Query(pattern=r"^[A-Z_]{1,20}$")] = None, limit: int = Page["limit"],
             offset: int = Page["offset"], ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """Journal entries dated from..to (YYYY-MM-DD, both included), of one kind (ref_type) or all, newest first, paged:
    lines, who posted it, and reversal links."""
    return out(finance.journals(db, ctx.tenant_id, start, to, ref_type, limit, offset))


@periods.get("")
def period_status(ctx: Ctx = Depends(require("reports.read")), db: Session = Depends(get_db)):
    """The company's time zone, its today, and the last day of its closed books (null: nothing is closed)."""
    return out(finance.period_status(db, ctx.tenant_id))


@periods.get("/close-check")
def close_check(through: Annotated[str, Query(pattern=MONTH)], ctx: Ctx = Depends(require("period.close")),
                db: Session = Depends(get_db)):
    """The pre-close checks of a month that has ended (YYYY-MM), as of its last day, closing nothing."""
    return out(finance.close_check(db, ctx.tenant_id, through))


@periods.post("/{month}/close")
def close_period(month: Annotated[str, Path(pattern=MONTH)], ctx: Ctx = Depends(require("period.close")),
                 db: Session = Depends(get_db), key: str | None = Idem):
    """Closes the books through month and every earlier month, if the pre-close checks pass (409 lists failures)."""
    return _run(db, ctx, key, f"period.close.{month}", lambda: finance.close_period(db, ctx, month), lambda r: r)


@periods.post("/{month}/reopen")
def reopen_period(month: Annotated[str, Path(pattern=MONTH)], b: ReopenIn, ctx: Ctx = Depends(require("period.close")),
                  db: Session = Depends(get_db), key: str | None = Idem):
    """Reopens month and every later month; the reason is kept in the audit log."""
    return _run(db, ctx, key, f"period.reopen.{month}", lambda: finance.reopen_period(db, ctx, month, b.reason),
                lambda r: r, b.model_dump_json())
