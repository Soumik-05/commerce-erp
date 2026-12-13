from pydantic import BaseModel, Field


class PartnerIn(BaseModel):
    kind: str = Field(pattern="^(vendor|customer)$")
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = Field(default=None, max_length=20)
    payment_terms_days: int = Field(default=30, ge=0, le=365, strict=True)   # whole days, up to a year
