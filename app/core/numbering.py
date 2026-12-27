"""Document numbers per tenant and prefix (PO-00001, MO-00001, SO-00001), or per tenant, prefix and financial year
(SH-2026-27-00001: shipments, roadmap 1.3)."""
from datetime import date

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
    prefix: Mapped[str] = mapped_column(String(20))   # the series: "SO", or "SH-2026-27" for a yearly one
    last: Mapped[int] = mapped_column(Integer, default=0)


def fy_label(day: date) -> str:
    """The Indian financial year (April to March) that day falls in: "2026-27" for 2026-04-01 to 2027-03-31. GST wants
    invoice and delivery challan numbers in a series unique per financial year (rules 46 and 55)."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def fy_short(day: date) -> str:
    """The financial year as "26-27" (2026-04-01 to 2027-03-31): invoices' series, INV-26-27-000001, 16 characters
    (rule 46; roadmap 1.5)."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def next_number(db: Session, tenant_id: int, prefix: str, year: str | None = None, width: int = 5) -> str:
    """The next number of prefix in the company, its counter row locked until the transaction ends; with year (a
    fy_label), of that year's own series: SH-2026-27-00001, at most 16 characters up to 99 999 a year. The number
    belongs to the posting's transaction, so a refused posting rolls it back and a series has no gaps. The first one:
    two requests at once both find no counter; the losing insert waits for the winner and does nothing, then both
    take the one row in turn (R8), so neither answers 500."""
    prefix = f"{prefix}-{year}" if year else prefix
    counter = select(DocCounter).where(DocCounter.tenant_id == tenant_id, DocCounter.prefix == prefix).with_for_update()
    row = db.scalar(counter)
    if row is None:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(insert(DocCounter).values(tenant_id=tenant_id, prefix=prefix, last=0).on_conflict_do_nothing())
        row = db.scalar(counter)
    row.last += 1
    db.flush()
    return f"{prefix}-{row.last:0{width}d}"
