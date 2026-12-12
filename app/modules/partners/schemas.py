from pydantic import BaseModel, Field


class PartnerIn(BaseModel):
    kind: str = Field(pattern="^(vendor|customer)$")
    name: str = Field(min_length=1, max_length=200)
    gstin: str | None = Field(default=None, max_length=20)
