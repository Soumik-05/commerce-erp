from pydantic import BaseModel, EmailStr, Field, field_validator


def _pw(v: str) -> str:
    if len(v.encode()) > 72:  # bcrypt ignores/rejects bytes past 72
        raise ValueError("Password must be at most 72 bytes")
    return v


class RegisterTenant(BaseModel):
    company: str = Field(min_length=2, max_length=200)
    email: EmailStr
    password: str = Field(min_length=10)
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


class MfaCode(BaseModel):
    """A code from the authenticator app (6 digits) or a backup code."""
    code: str = Field(min_length=1, max_length=40)


class MfaToken(BaseModel):
    """The mfa_token the password step answered with."""
    mfa_token: str = Field(min_length=1, max_length=2000)


class MfaLoginCode(MfaCode):
    """The second step of a login: the mfa_token the password step answered with, and a code."""
    mfa_token: str = Field(min_length=1, max_length=2000)
