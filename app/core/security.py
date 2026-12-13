"""Password hashing and JWT encode/decode. Roles and permissions belong to the identity module."""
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
