from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.types import Price


def _pw(v: str) -> str:
    if len(v.encode()) > 72:  # bcrypt ignores/rejects bytes past 72
        raise ValueError("Password must be at most 72 bytes")
    return v


class RegisterTenant(BaseModel):
    company: str = Field(min_length=2, max_length=200)
    email: EmailStr
    password: str = Field(min_length=10)
    gstin: str = Field(max_length=30)         # the company's GSTIN (roadmap 1.4), checked by the service
    _lower = field_validator("email")(lambda v: v.lower())
    _pw = field_validator("password")(_pw)


class ResetRequest(BaseModel):
    email: EmailStr
    _lower = field_validator("email")(lambda v: v.lower())


class ResetConfirm(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=10)
    _pw = field_validator("password")(_pw)


class NewUser(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10)
    role: str
    _lower = field_validator("email")(lambda v: v.lower())
    _pw = field_validator("password")(_pw)


class InviteIn(BaseModel):
    """POST /users/invite: the new user's email and role; they choose their password with the emailed link."""
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    role: str = Field(min_length=1, max_length=20)
    _lower = field_validator("email")(lambda v: v.lower())


class RoleIn(BaseModel):
    """PATCH /users/{id}: the user's new role."""
    model_config = ConfigDict(extra="forbid")
    role: str = Field(min_length=1, max_length=20)


class MfaCode(BaseModel):
    """A code from the authenticator app (6 digits) or a backup code."""
    code: str = Field(min_length=1, max_length=40)


class MfaToken(BaseModel):
    """The mfa_token the password step answered with."""
    mfa_token: str = Field(min_length=1, max_length=2000)


class MfaLoginCode(MfaCode):
    """The second step of a login: the mfa_token the password step answered with, and a code."""
    mfa_token: str = Field(min_length=1, max_length=2000)


class CompanySettingsIn(BaseModel):
    """PATCH /company/settings: the settings to change, at least one; others are left as they are."""
    model_config = ConfigDict(extra="forbid")
    po_approval_threshold: Price | None = None
    bill_price_tolerance_pct: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)
    bill_price_tolerance_amount: Price | None = None
    gstin: str | None = Field(default=None, max_length=30)   # roadmap 1.4: the state follows it; never removed
    address: str | None = Field(default=None, max_length=500)   # roadmap 1.5: null or blank clears it

    @model_validator(mode="after")
    def _some(self):
        if not self.model_fields_set:
            raise ValueError("Give at least one setting to change")
        if any(getattr(self, k) is None for k in self.model_fields_set - {"gstin", "address"}):  # those: the service
            raise ValueError("A setting cannot be empty")
        return self
