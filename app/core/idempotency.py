"""Idempotent posting: a retry with the same Idempotency-Key and the same request gets the stored response."""
import hashlib
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .context import Ctx
from .db import Base, Json, tfk, utcnow
from .errors import DomainError
from .http import out


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("tenant_id", "scope", "key"), tfk("idempotency_keys", "user_id", "users"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(100))
    user_id: Mapped[int] = mapped_column(Integer)
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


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


def _run(db, ctx, key, scope, fn, render, body=""):
    """Router side: run fn idempotently and store the rendered, JSON-safe response."""
    return run_idempotent(db, ctx, key, scope, body, lambda: out(render(fn())))
