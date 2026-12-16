from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, gst_state_check, one_of, pg_check, tenant_unique
from app.core.gst import GSTIN_PATTERN


PARTNER_KINDS = ("vendor", "customer")


class Partner(Base):
    __tablename__ = "partners"
    __table_args__ = (tenant_unique("partners"), Index("ix_partners_tenant_kind", "tenant_id", "kind"),
                      one_of("partners", "kind", PARTNER_KINDS),
                      CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="ck_partners_payment_terms"),
                      gst_state_check("partners", "state_code"), pg_check(f"gstin ~ '{GSTIN_PATTERN}'", "ck_partners_gstin"),
                      CheckConstraint("gstin IS NULL OR state_code = substr(gstin, 1, 2)", name="ck_partners_gstin_state"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # vendor | customer
    name: Mapped[str] = mapped_column(String(200))
    # GST (roadmap 1.4): the GSTIN, upper case without spaces, its check character checked by the API (a customer with
    # one is B2B); the GST state code (a customer's place of supply, the state a supplier charges from), the GSTIN's
    # first two digits when it has one. Required by the API; partners from before 1.4 without a GSTIN have none yet.
    gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    state_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    # postal address, as typed (roadmap 1.5: a tax invoice names the recipient's; invoices freeze it), optional
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # days to pay: a supplier bill is due its bill date plus these, unless the bill gives a due date (0.2.7)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
