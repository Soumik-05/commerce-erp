from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, one_of, tenant_unique


PARTNER_KINDS = ("vendor", "customer")


class Partner(Base):
    __tablename__ = "partners"
    __table_args__ = (tenant_unique("partners"), Index("ix_partners_tenant_kind", "tenant_id", "kind"),
                      one_of("partners", "kind", PARTNER_KINDS),
                      CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="ck_partners_payment_terms"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # vendor | customer
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # days to pay: a supplier bill is due its bill date plus these, unless the bill gives a due date (0.2.7)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
