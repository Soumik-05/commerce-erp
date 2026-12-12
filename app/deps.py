from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from .db import get_db
from .models import User
from .security import allowed, decode_token

oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")


@dataclass
class Ctx:
    user_id: int
    tenant_id: int
    role: str


def current(token: str = Depends(oauth2), db: Session = Depends(get_db)) -> Ctx:
    try:
        p = decode_token(token)
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired token")
    try:
        uid, tid = int(p["sub"]), int(p["tid"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(401, "Invalid token")
    user = db.get(User, uid)
    if not user or not user.active or user.tenant_id != tid:
        raise HTTPException(401, "User not found or inactive")
    return Ctx(user.id, user.tenant_id, user.role)  # role from DB, not the token


def require(perm: str):
    def dep(ctx: Ctx = Depends(current)) -> Ctx:
        if not allowed(ctx.role, perm):
            raise HTTPException(403, f"Missing permission: {perm}")
        return ctx
    return dep
