"""Vendors and customers. Other modules read, lock and add partners only through these functions."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import gst
from app.core.audit import audit, create_audited
from app.core.context import Ctx
from app.core.errors import DomainError

from .models import Partner

STATE_NEEDED = "A GST state code is needed (or a GSTIN, which names it)"


def gst_problem(gstin: str | None, state_code: str | None, state_given: bool = True) -> tuple[str | None, str | None, str | None]:
    """(GSTIN normalised, state code, problem or None) for a partner's GST details (roadmap 1.4). Without a state the
    GSTIN gives it; with both they must agree. state_given False: the state was not stated, so the GSTIN's wins."""
    g = gst.normalise_gstin(gstin)
    if g is not None:
        problem = gst.gstin_problem(g)
        if problem:
            return g, state_code, problem
        if state_code is None or not state_given:
            state_code = gst.gstin_state(g)
        elif state_code != gst.gstin_state(g):
            return g, state_code, f"This GSTIN is registered in state {gst.gstin_state(g)}, not {state_code}"
    if state_code is None:
        return g, None, STATE_NEEDED
    if not gst.valid_state(state_code):
        return g, state_code, f"Not a GST state code: {state_code}"
    return g, state_code, None


def _checked(gstin: str | None, state_code: str | None, state_given: bool = True) -> tuple[str | None, str]:
    g, state, problem = gst_problem(gstin, state_code, state_given)
    if problem:
        raise DomainError(422, problem)
    return g, state


def address(text: str | None) -> str | None:
    """A postal address as typed, its ends trimmed; None for nothing (roadmap 1.5)."""
    return (text or "").strip() or None


def create_partner(db: Session, ctx: Ctx, fields: dict) -> Partner | None:
    """None if the partner breaks a unique constraint (the transaction is rolled back). 422 for GST details that are
    not valid (gst_problem)."""
    fields["gstin"], fields["state_code"] = _checked(fields.get("gstin"), fields.get("state_code"))
    fields["address"] = address(fields.get("address"))
    return create_audited(db, ctx, Partner(tenant_id=ctx.tenant_id, **fields), "partner")


def update_partner(db: Session, ctx: Ctx, partner_id: int, changes: dict) -> Partner:
    """Changes a partner's name, GSTIN, state or payment terms (master.write), the row locked; a new GSTIN brings its
    state unless one is given; the result must pass gst_problem (422). Audits the fields whose value changes. 404 for
    another company's partner."""
    p = db.scalar(select(Partner).where(Partner.id == partner_id, Partner.tenant_id == ctx.tenant_id)
                  .with_for_update().execution_options(populate_existing=True))
    if p is None:
        raise DomainError(404, "Partner not found")
    if "state_code" in changes and changes["state_code"] is None:
        raise DomainError(422, STATE_NEEDED)
    gstin = changes["gstin"] if "gstin" in changes else p.gstin
    state = changes.get("state_code", p.state_code)
    changes["gstin"], changes["state_code"] = _checked(gstin, state, state_given="state_code" in changes or
                                                       "gstin" not in changes)
    if "address" in changes:
        changes["address"] = address(changes["address"])
    done = {}
    for field, value in changes.items():
        if getattr(p, field) != value:
            done[field] = {"from": getattr(p, field), "to": value}
            setattr(p, field, value)
    if done:
        db.flush()
        audit(db, ctx, "partner", p.id, "update", {"changes": done})
    return p


def list_partners(db: Session, tenant_id: int, kind: str | None):
    q = select(Partner).where(Partner.tenant_id == tenant_id)
    if kind:
        q = q.where(Partner.kind == kind)
    return db.scalars(q.order_by(Partner.name))


def get_partner(db: Session, partner_id: int) -> Partner | None:
    """By id, any tenant: the caller checks partner.tenant_id and partner.kind."""
    return db.get(Partner, partner_id)


def lock_partner(db: Session, tenant_id: int, partner_id: int) -> None:
    """SELECT ... FOR UPDATE on the partner row, held until commit (serialises work per vendor)."""
    db.scalar(select(Partner.id).where(Partner.id == partner_id,
                                       Partner.tenant_id == tenant_id).with_for_update())


def partner_keys(db: Session, tenant_id: int) -> set:
    """{(kind, lower-case name)} of this tenant's partners."""
    return {(p.kind, p.name.lower()) for p in db.scalars(select(Partner).where(Partner.tenant_id == tenant_id))}


def add_partner(db: Session, tenant_id: int, kind: str, name: str, gstin: str | None, state_code: str,
                addr: str | None = None) -> Partner:
    """Adds without flushing: the caller flushes once (Excel import), having checked the GST details (gst_problem)."""
    partner = Partner(tenant_id=tenant_id, kind=kind, name=name, gstin=gstin, state_code=state_code, address=address(addr))
    db.add(partner)
    return partner
