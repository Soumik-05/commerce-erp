from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require

from . import service
from .schemas import PartnerIn

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)


@router.post("/partners", status_code=201)
def create_partner(b: PartnerIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = service.create_partner(db, ctx, b.model_dump())
    if o is None:
        raise HTTPException(409, "partner already exists")
    return {"id": o.id}


@router.get("/partners")
def list_partners(kind: str | None = Query(default=None, pattern="^(vendor|customer)$"),
                  ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    return [{"id": r.id, "kind": r.kind, "name": r.name, "gstin": r.gstin, "payment_terms_days": r.payment_terms_days}
            for r in service.list_partners(db, ctx.tenant_id, kind)]
