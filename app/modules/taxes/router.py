from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service as taxes

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/gst")
def gst_summary(start: Annotated[date, Query(alias="from")], to: date, ctx: Ctx = Depends(require("reports.read")),
                db: Session = Depends(get_db)):
    """Output and input GST of the invoices and supplier bills posted from..to (YYYY-MM-DD, both included), by rate and
    type, the net per type, and each total against its account (roadmap 1.4)."""
    return out(taxes.gst_summary(db, ctx.tenant_id, start, to))
