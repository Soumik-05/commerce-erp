from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from . import audit, mail
from .context import Ctx
from .db import get_db
from .deps import AuthFirstRoute, require
from .http import out

router = APIRouter(prefix="/reports", tags=["reports"], route_class=AuthFirstRoute)
# Development and tests only: main.py does not include this router in production.
dev = APIRouter(prefix="/dev", tags=["dev"], route_class=AuthFirstRoute)


@router.get("/audit")
def audit_log(limit: int = Query(50, le=500), ctx: Ctx = Depends(require("users.write")),
              db: Session = Depends(get_db)):
    rows = audit.list_entries(db, ctx.tenant_id, limit)
    return out([{"id": a.id, "user_id": a.user_id, "entity": a.entity, "entity_id": a.entity_id,
                 "action": a.action, "detail": a.detail, "at": a.created_at} for a in rows])


@dev.get("/outbox")
def outbox(to: str | None = Query(None, max_length=254), limit: int = Query(20, ge=1, le=200),
           ctx: Ctx = Depends(require("outbox.read")), db: Session = Depends(get_db)):
    """Emails the outbox backend kept instead of sending, newest first. Admins only (outbox.read: no role but
    admin has it), their own company only."""
    rows = mail.list_outbox(db, ctx.tenant_id, to.strip().lower() if to else None, limit)
    return out([{"id": e.id, "to": e.to_address, "subject": e.subject, "body": e.body, "at": e.created_at}
                for e in rows])
