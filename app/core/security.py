"""Password hashing and JWT encode/decode. Roles and permissions belong to the identity module."""
import hashlib
import hmac
from datetime import datetime, timezone

import bcrypt
import jwt

from .config import settings


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def create_token(user_id: int, tenant_id: int, role: str, session_id: int, issued_at: datetime | None = None) -> str:
    """An access token for one login session (sid). iat is kept to the microsecond (a JWT NumericDate may have a
    fraction): a password reset ends every token issued before it, and a login right after a reset must not count as
    before it. The same arguments give the same token, so a token can be issued again exactly."""
    iat = (issued_at or datetime.now(timezone.utc)).timestamp()
    return jwt.encode({"sub": str(user_id), "tid": tenant_id, "role": role, "sid": session_id, "iat": iat,
                       "exp": iat + settings.token_minutes * 60}, settings.secret_key, algorithm=settings.algorithm)


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])


# ---- the mfa_token of a two-step login (roadmap 0.2.3): proof that the password was right, for the code step. Signed
# with a key of its own (derived from SECRET_KEY), so it never passes as an access token, nor an access token as one.
MFA_TICKET_MINUTES = 10
_MFA_TICKET_KEY = hmac.new(settings.secret_key.encode(), b"erp mfa ticket", hashlib.sha256).digest()


def create_mfa_ticket(user_id: int, tenant_id: int, purpose: str, issued_at: datetime | None = None) -> str:
    """purpose: "code" (answer with a code) or "enrol" (set two-factor up first)."""
    iat = (issued_at or datetime.now(timezone.utc)).timestamp()
    return jwt.encode({"sub": str(user_id), "tid": tenant_id, "purpose": purpose, "iat": iat,
                       "exp": iat + MFA_TICKET_MINUTES * 60}, _MFA_TICKET_KEY, algorithm=settings.algorithm)


def decode_mfa_ticket(token: str) -> dict:
    return jwt.decode(token, _MFA_TICKET_KEY, algorithms=[settings.algorithm])
