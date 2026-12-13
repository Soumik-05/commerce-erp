"""Password hashing and JWT encode/decode. Roles and permissions belong to the identity module."""
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from .config import settings


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def create_token(user_id: int, tenant_id: int, role: str) -> str:
    now = datetime.now(timezone.utc)
    # iat to the microsecond (a JWT NumericDate may have a fraction): a password reset ends every token issued
    # before it (core.deps), and a login right after a reset must not count as before it
    return jwt.encode({"sub": str(user_id), "tid": tenant_id, "role": role, "iat": now.timestamp(),
                       "exp": now + timedelta(minutes=settings.token_minutes)},
                      settings.secret_key, algorithm=settings.algorithm)


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
