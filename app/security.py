from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from .config import settings

PERMISSIONS = {
    "admin": {"*"},
    "purchaser": {"master.read", "purchase.write", "purchase.read", "inventory.read"},
    "warehouse": {"master.read", "purchase.receive", "purchase.read", "inventory.read",
                  "production.write", "production.read"},
    "sales": {"master.read", "sales.write", "sales.read", "inventory.read"},
    "accountant": {"master.read", "finance.write", "reports.read", "inventory.read",
                   "purchase.read", "sales.read", "production.read"},
}


def allowed(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def create_token(user_id: int, tenant_id: int, role: str) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=settings.token_minutes)
    return jwt.encode({"sub": str(user_id), "tid": tenant_id, "role": role, "exp": exp},
                      settings.secret_key, algorithm=settings.algorithm)


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
