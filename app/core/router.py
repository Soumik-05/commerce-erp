from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from . import audit
from .context import Ctx
from .db import get_db
from .deps import AuthFirstRoute, require
from .http import out

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)


@router.get("/audit")
def audit_log(limit: int = Query(50, le=500), ctx: Ctx = Depends(require("users.write")),
              db: Session = Depends(get_db)):
    rows = audit.list_entries(db, ctx.tenant_id, limit)
    return out([{"id": a.id, "user_id": a.user_id, "entity": a.entity, "entity_id": a.entity_id,
                 "action": a.action, "detail": a.detail, "at": a.created_at} for a in rows])
