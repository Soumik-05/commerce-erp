from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.types import StateCode


class PartnerIn(BaseModel):
    kind: str = Field(pattern="^(vendor|customer)$")
    name: str = Field(min_length=1, max_length=200)
    # GST (roadmap 1.4): a GSTIN as typed (case and spaces do not matter), checked by the service, and the GST state
    # code; one of them is needed (a GSTIN names its state)
    gstin: str | None = Field(default=None, max_length=30)
    state_code: StateCode | None = None
    payment_terms_days: int = Field(default=30, ge=0, le=365, strict=True)   # whole days, up to a year
    address: str | None = Field(default=None, max_length=500)               # postal address (roadmap 1.5)


class PartnerPatch(BaseModel):
    """PATCH /partners/{id}: the fields to change, at least one. The kind never changes; gstin may be cleared (null).
    A new GSTIN brings its state unless state_code is given too."""
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    gstin: str | None = Field(default=None, max_length=30)
    state_code: StateCode | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365, strict=True)
    address: str | None = Field(default=None, max_length=500)               # null or blank: none

    @model_validator(mode="after")
    def _some(self):
        if not self.model_fields_set:
            raise ValueError("Give at least one field to change")
        nulls = [k for k in self.model_fields_set & {"name", "payment_terms_days"} if getattr(self, k) is None]
        if nulls:
            raise ValueError(f"{', '.join(sorted(nulls))} cannot be empty")
        return self
