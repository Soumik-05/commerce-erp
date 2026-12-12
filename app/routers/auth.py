from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.config import settings
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import current, require
from app.core.ratelimit import limiter
from app.core.security import create_token, hash_password, verify_password
from ..models import Tenant, User
from ..security import PERMISSIONS
from ..services import finance

router = APIRouter(tags=["auth"])
LOGIN_WINDOW, REGISTER_WINDOW = 900, 3600
DUMMY_HASH = hash_password("dummy-password-for-timing")  # equalises login time for unknown emails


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


class NewUser(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10)
    role: str
    _lower = field_validator("email")(lambda v: v.lower())
    _pw = field_validator("password")(_pw)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/auth/register-tenant", status_code=201)
def register_tenant(body: RegisterTenant, request: Request, db: Session = Depends(get_db)):
    if not settings.allow_signup:
        raise HTTPException(403, "Signup is disabled; ask an administrator")
    key = f"reg:{_ip(request)}"
    if limiter.count(key, REGISTER_WINDOW) >= settings.rate_register_ip:
        raise HTTPException(429, "Too many signups from this address")
    limiter.record(key, REGISTER_WINDOW)
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(409, "Email already registered")
    tenant = Tenant(name=body.company)
    db.add(tenant)
    db.flush()
    finance.seed_accounts(db, tenant.id)
    user = User(tenant_id=tenant.id, email=body.email, role="admin",
                password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    return {"tenant_id": tenant.id, "user_id": user.id}


@router.post("/auth/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    email = form.username.strip().lower()
    ip_key, email_key = f"login:ip:{_ip(request)}", f"login:email:{email}"
    if (limiter.count(ip_key, LOGIN_WINDOW) >= settings.rate_login_ip
            or limiter.count(email_key, LOGIN_WINDOW) >= settings.rate_login_email):
        raise HTTPException(429, "Too many failed attempts; try again later")
    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(form.password, user.password_hash if user else DUMMY_HASH)  # always one bcrypt check
    if not (user and ok and user.active):
        limiter.record(ip_key, LOGIN_WINDOW)
        limiter.record(email_key, LOGIN_WINDOW)
        raise HTTPException(401, "Incorrect email or password")
    limiter.clear(email_key)
    return {"access_token": create_token(user.id, user.tenant_id, user.role), "token_type": "bearer"}


@router.post("/users", status_code=201)
def create_user(body: NewUser, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    if body.role not in PERMISSIONS:
        raise HTTPException(422, f"Role must be one of {sorted(PERMISSIONS)}")
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(409, "Email already registered")
    user = User(tenant_id=ctx.tenant_id, email=body.email, role=body.role,
                password_hash=hash_password(body.password))
    db.add(user)
    db.flush()
    audit(db, ctx, "user", user.id, "create", {"role": body.role})
    db.commit()
    return {"id": user.id, "email": user.email, "role": user.role}


@router.post("/users/{user_id}/deactivate")
def deactivate_user(user_id: int, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user or user.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found")
    if user.id == ctx.user_id:
        raise HTTPException(409, "You cannot deactivate yourself")
    user.active = False  # takes effect immediately: the token's user is re-checked on every request
    audit(db, ctx, "user", user.id, "deactivate")
    db.commit()
    return {"id": user.id, "active": False}


@router.get("/me")
def me(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Who am I and what may I do: the UI uses this to show the right home screen."""
    user, tenant = db.get(User, ctx.user_id), db.get(Tenant, ctx.tenant_id)
    perms = PERMISSIONS.get(ctx.role, set())
    return {"id": user.id, "email": user.email, "role": ctx.role, "company": tenant.name,
            "permissions": ["*"] if "*" in perms else sorted(perms)}
