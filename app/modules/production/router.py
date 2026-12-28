from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, require
from app.core.http import Idem, Page, out
from app.core.idempotency import _run
from app.core.schemas import PostingIn, ReverseIn, posting_body

from . import service as production
from .schemas import BOMIn, MOIn, mo_dict

router = APIRouter(tags=["master data"], route_class=AuthFirstRoute)
operations = APIRouter(tags=["operations"], route_class=AuthFirstRoute)


@router.post("/boms", status_code=201)
def create_bom(b: BOMIn, ctx: Ctx = Depends(require("master.write")), db: Session = Depends(get_db)):
    problem = production.bom_problem(db, ctx.tenant_id, b.item_id, [l.component_id for l in b.lines])
    if problem == "missing":
        raise HTTPException(404, "Item or component not found")
    if problem == "invalid":
        raise HTTPException(422, "BOM must be for a finished item and cannot contain itself")
    o = production.create_bom(db, ctx, b.item_id, b.output_qty, [l.model_dump() for l in b.lines])
    if o is None:
        raise HTTPException(409, "bom already exists")
    return {"id": o.id}


@operations.get("/production-orders")
def list_mos(status: str | None = None, limit: int = Page["limit"], offset: int = Page["offset"],
             ctx: Ctx = Depends(require("production.read")), db: Session = Depends(get_db)):
    found = list(production.list_orders(db, ctx.tenant_id, status, limit, offset))
    may = production.reversible(db, ctx, found)
    return out([mo_dict(r, r.id in may) for r in found])


@operations.get("/production-orders/{order_id}")
def get_mo(order_id: int, ctx: Ctx = Depends(require("production.read")), db: Session = Depends(get_db)):
    o = production.find_order(db, ctx.tenant_id, order_id)
    return out(mo_dict(o, o.id in production.reversible(db, ctx, [o])))


@operations.post("/production-orders", status_code=201)
def create_mo(b: MOIn, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db),
              key: str | None = Idem):
    return _run(db, ctx, key, "mo.create", lambda: production.create_order(db, ctx, b.item_id, b.warehouse_id, b.qty),
                mo_dict, b.model_dump_json())


@operations.get("/production-orders/{order_id}/requirements")
def mo_requirements(order_id: int, ctx: Ctx = Depends(require("production.read")), db: Session = Depends(get_db)):
    return out(production.requirements(db, ctx, production.get_order(db, ctx, order_id, lock=False)))


@operations.post("/production-orders/{order_id}/release")
def release_mo(order_id: int, ctx: Ctx = Depends(require("production.write")), db: Session = Depends(get_db),
               key: str | None = Idem):
    return _run(db, ctx, key, f"mo.release.{order_id}", lambda: production.release(db, ctx, order_id), mo_dict)


@operations.post("/production-orders/{order_id}/complete")
def complete_mo(order_id: int, b: PostingIn | None = None, ctx: Ctx = Depends(require("production.write")),
                db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"mo.complete.{order_id}",
                lambda: production.complete(db, ctx, order_id, b and b.posting_date), mo_dict, posting_body(b))


@operations.post("/production-orders/{order_id}/completion/reverse")
def reverse_mo_completion(order_id: int, b: ReverseIn, ctx: Ctx = Depends(require("posting.reverse")),
                          db: Session = Depends(get_db), key: str | None = Idem):
    return _run(db, ctx, key, f"mo.complete.reverse.{order_id}",
                lambda: production.reverse_completion(db, ctx, order_id, b.reason, b.posting_date), mo_dict,
                b.model_dump_json(exclude_none=True))
