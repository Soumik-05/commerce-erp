"""Vendors and customers. Other modules read, lock and add partners only through these functions."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import create_audited
from app.core.context import Ctx

from .models import Partner


def create_partner(db: Session, ctx: Ctx, fields: dict) -> Partner | None:
    """None if the partner breaks a unique constraint (the transaction is rolled back)."""
    return create_audited(db, ctx, Partner(tenant_id=ctx.tenant_id, **fields), "partner")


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


def add_partner(db: Session, tenant_id: int, kind: str, name: str, gstin: str | None) -> Partner:
    """Adds without flushing: the caller flushes once (Excel import)."""
    partner = Partner(tenant_id=tenant_id, kind=kind, name=name, gstin=gstin)
    db.add(partner)
    return partner
