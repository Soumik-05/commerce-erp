"""Document numbers per tenant and prefix (PO-00001, MO-00001, SO-00001)."""
from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base


class DocCounter(Base):
    __tablename__ = "doc_counters"
    __table_args__ = (UniqueConstraint("tenant_id", "prefix"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    prefix: Mapped[str] = mapped_column(String(10))
    last: Mapped[int] = mapped_column(Integer, default=0)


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
