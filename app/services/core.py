"""Shared helpers: numbering, audit, reference validation, idempotent execution."""
import hashlib

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..deps import Ctx
from ..errors import DomainError
from ..models import AuditLog, DocCounter, IdempotencyKey, Item, Warehouse


def next_number(db: Session, tenant_id: int, prefix: str) -> str:
    row = db.scalar(select(DocCounter).where(DocCounter.tenant_id == tenant_id,
                                             DocCounter.prefix == prefix).with_for_update())
    if row is None:
        row = DocCounter(tenant_id=tenant_id, prefix=prefix, last=0)
        db.add(row)
        db.flush()
    row.last += 1
    db.flush()
    return f"{prefix}-{row.last:05d}"


def audit(db: Session, ctx: Ctx, entity: str, entity_id: int, action: str, detail=None):
    db.add(AuditLog(tenant_id=ctx.tenant_id, user_id=ctx.user_id, entity=entity,
                    entity_id=entity_id, action=action, detail=detail or {}))


def ensure_items(db: Session, tenant_id: int, ids) -> None:
    """Every referenced id must belong to THIS tenant (blocks cross-tenant references)."""
    ids = set(ids)
    found = set(db.scalars(select(Item.id).where(Item.tenant_id == tenant_id, Item.id.in_(ids))))
    if ids - found:
        raise DomainError(404, "Item not found", {"item_ids": sorted(ids - found)})


def ensure_warehouse(db: Session, tenant_id: int, wh_id: int) -> None:
    wh = db.get(Warehouse, wh_id)
    if not wh or wh.tenant_id != tenant_id:
        raise DomainError(404, "Warehouse not found")


def run_idempotent(db: Session, ctx: Ctx, key: str | None, scope: str, body: str, fn):
    """Run fn() and commit. A retry with the same key AND same request returns the stored
    response; the same key with a different request or user is rejected."""
    fp = hashlib.sha256(f"{scope}|{body}".encode()).hexdigest()
    if key:
        hit = db.scalar(select(IdempotencyKey).where(
            IdempotencyKey.tenant_id == ctx.tenant_id, IdempotencyKey.scope == scope,
            IdempotencyKey.key == key))
        if hit:
            if hit.request_hash != fp or hit.user_id != ctx.user_id:
                raise DomainError(422, "Idempotency-Key was already used for a different request")
            return hit.response
    result = fn()
    if key:
        db.add(IdempotencyKey(tenant_id=ctx.tenant_id, scope=scope, key=key, user_id=ctx.user_id,
                              request_hash=fp, response=result))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise DomainError(409, "Concurrent request with the same idempotency key")
    return result
