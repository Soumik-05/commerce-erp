from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core import gst
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import out

from . import service
from .schemas import PartnerIn, PartnerPatch

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)


@router.post("/partners", status_code=201)
def create_partner(b: PartnerIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    o = service.create_partner(db, ctx, b.model_dump())
    if o is None:
        raise HTTPException(409, "partner already exists")
    return {"id": o.id}


def partner_dict(p) -> dict:
    """A partner; GST (roadmap 1.4): its GSTIN, its state code and b2b (it has a GSTIN: a registered business)."""
    return {"id": p.id, "kind": p.kind, "name": p.name, "gstin": p.gstin, "state_code": p.state_code,
            "b2b": p.gstin is not None, "payment_terms_days": p.payment_terms_days, "address": p.address}


@router.get("/partners")
def list_partners(kind: str | None = Query(default=None, pattern="^(vendor|customer)$"),
                  ctx: Ctx = Depends(require("master.read")), db: Session = Depends(get_db)):
    return [partner_dict(r) for r in service.list_partners(db, ctx.tenant_id, kind)]


@router.patch("/partners/{partner_id}")
def update_partner(partner_id: int, b: PartnerPatch, ctx: Ctx = Depends(require("master.write")),
                   db: Session = Depends(get_db)):
    """Changes the fields given, audited (roadmap 1.4: GSTIN and state; documents already made keep theirs)."""
    p = service.update_partner(db, ctx, partner_id, b.model_dump(exclude_unset=True))
    db.commit()
    return partner_dict(p)


@router.get("/gst/states")
def gst_states(ctx: Ctx = Depends(require("master.read"))):
    """The GST state codes a place of supply can have, with their names, for the screens (roadmap 1.4)."""
    return out([{"code": code, "name": name} for code, name in gst.STATES.items()])
