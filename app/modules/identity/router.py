from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, current, require
from app.core.ratelimit import limiter
from app.core.security import create_token, hash_password, verify_password

from . import service
from .schemas import NewUser, RegisterTenant

router = APIRouter(tags=["auth"], route_class=AuthFirstRoute)
LOGIN_WINDOW, REGISTER_WINDOW = 900, 3600
DUMMY_HASH = hash_password("dummy-password-for-timing")  # equalises login time for unknown emails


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
    if service.user_by_email(db, body.email):
        raise HTTPException(409, "Email already registered")
    tenant, user = service.create_company(db, body.company, body.email, body.password)
    db.commit()
    return {"tenant_id": tenant.id, "user_id": user.id}


@router.post("/auth/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    email, ip = form.username.strip().lower(), _ip(request)
    who = email[:254]  # no real address is longer; keeps the limiter's keys small
    pair_key = f"login:email-ip:{who}|{ip}"
    limits = {pair_key: settings.rate_login_email_ip,           # the lockout: this address from this IP
              f"login:ip:{ip}": settings.rate_login_ip,          # this IP, any address
              f"login:email:{who}": settings.rate_login_email}   # this address from every IP: a higher ceiling
    if any(limiter.count(key, LOGIN_WINDOW) >= n for key, n in limits.items()):
        raise HTTPException(429, "Too many failed attempts; try again later")
    user = service.user_by_email(db, email)
    ok = verify_password(form.password, user.password_hash if user else DUMMY_HASH)  # always one bcrypt check
    if not (user and ok and user.active):
        for key in limits:
            limiter.record(key, LOGIN_WINDOW)
        raise HTTPException(401, "Incorrect email or password")
    limiter.clear(pair_key)  # not the per-email count: the owner logging in must not reset a guesser's ceiling
    return {"access_token": create_token(user.id, user.tenant_id, user.role), "token_type": "bearer"}


@router.post("/users", status_code=201)
def create_user(body: NewUser, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    if body.role not in service.role_names():
        raise HTTPException(422, f"Role must be one of {service.role_names()}")
    if service.user_by_email(db, body.email):
        raise HTTPException(409, "Email already registered")
    user = service.create_user(db, ctx, body.email, body.role, body.password)
    db.commit()
    return {"id": user.id, "email": user.email, "role": user.role}


@router.post("/users/{user_id}/deactivate")
def deactivate_user(user_id: int, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    user = service.get_user(db, user_id)
    if not user or user.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found")
    if user.id == ctx.user_id:
        raise HTTPException(409, "You cannot deactivate yourself")
    service.deactivate_user(db, ctx, user)
    db.commit()
    return {"id": user.id, "active": False}


@router.get("/me")
def me(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Who am I and what may I do: the UI uses this to show the right home screen."""
    user, tenant = service.get_user(db, ctx.user_id), service.get_tenant(db, ctx.tenant_id)
    return {"id": user.id, "email": user.email, "role": ctx.role, "company": tenant.name,
            "permissions": service.permissions_for(ctx.role)}
