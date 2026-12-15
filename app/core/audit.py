"""Audit trail: who did what to which record. Append-only: database triggers reject UPDATE, DELETE and TRUNCATE."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .context import Ctx
from .db import Base, Json, tfk, utcnow


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_entity", "tenant_id", "entity", "entity_id"), tfk("audit_log", "user_id", "users"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", name="fk_audit_log_tenant_id"), index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    entity: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    detail: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def audit(db: Session, ctx: Ctx, entity: str, entity_id: int, action: str, detail=None):
    db.add(AuditLog(tenant_id=ctx.tenant_id, user_id=ctx.user_id, entity=entity,
                    entity_id=entity_id, action=action, detail=detail or {}))


def create_audited(db: Session, ctx: Ctx, obj, entity: str):
    """Insert obj, audit its creation and commit. Returns None, with the transaction rolled back, when obj
    breaks a unique constraint: the caller answers 409 "<entity> already exists"."""
    db.add(obj)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return None
    audit(db, ctx, entity, obj.id, "create")
    db.commit()
    return obj


def list_entries(db: Session, tenant_id: int, limit: int):
    """Newest first."""
    return db.scalars(select(AuditLog).where(AuditLog.tenant_id == tenant_id)
                      .order_by(AuditLog.id.desc()).limit(limit))
