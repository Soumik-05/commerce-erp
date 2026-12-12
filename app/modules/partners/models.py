from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, tenant_unique


class Partner(Base):
    __tablename__ = "partners"
    __table_args__ = (tenant_unique("partners"), Index("ix_partners_tenant_kind", "tenant_id", "kind"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # vendor | customer
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
