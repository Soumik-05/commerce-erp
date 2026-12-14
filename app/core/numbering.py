"""Document numbers per tenant and prefix (PO-00001, MO-00001, SO-00001)."""
from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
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
    """The next number of prefix in the company, its counter row locked until the transaction ends. The first one:
    two requests at once both find no counter; the losing insert waits for the winner and does nothing, then both
    take the one row in turn (R8), so neither answers 500."""
    counter = select(DocCounter).where(DocCounter.tenant_id == tenant_id, DocCounter.prefix == prefix).with_for_update()
    row = db.scalar(counter)
    if row is None:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(insert(DocCounter).values(tenant_id=tenant_id, prefix=prefix, last=0).on_conflict_do_nothing())
        row = db.scalar(counter)
    row.last += 1
    db.flush()
    return f"{prefix}-{row.last:05d}"
