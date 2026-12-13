from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core import mail
from app.core.config import settings
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, current, require
from app.core.ratelimit import limiter
from app.core.security import create_token, hash_password, verify_password

from . import service
from .schemas import NewUser, RegisterTenant, ResetConfirm, ResetRequest

router = APIRouter(tags=["auth"], route_class=AuthFirstRoute)
LOGIN_WINDOW, REGISTER_WINDOW, RESET_WINDOW = 900, 3600, 3600
DUMMY_HASH = hash_password("dummy-password-for-timing")  # equalises login time for unknown emails
RESET_LIMITED = "Too many reset requests; try again later"
REFRESH_COOKIE, SESSION_ENDED = "erp_refresh", "Session ended; sign in again"


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _lockout_key(email: str, ip: str) -> str:
    """The login lockout: this address from this IP. At most 254 characters of the address (no real one is
    longer), so the limiter's keys stay small."""
    return f"login:email-ip:{email[:254]}|{ip}"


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
    pair_key = _lockout_key(email, ip)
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
    grant = service.start_session(db, user)
    db.commit()
    return _granted(grant)


def _cookie() -> dict:
    """The refresh cookie: never readable by scripts, sent only to /auth/* and never by another site; HTTPS only in
    production."""
    return {"path": "/auth", "httponly": True, "samesite": "strict", "secure": settings.is_production}


def _granted(grant: service.Grant) -> JSONResponse:
    """The access token in the body (the client keeps it in memory), the refresh token in the cookie only."""
    u = grant.user
    r = JSONResponse({"access_token": create_token(u.id, u.tenant_id, u.role, grant.session_id, grant.issued_at),
                      "token_type": "bearer", "expires_in": settings.token_minutes * 60})
    r.set_cookie(REFRESH_COOKIE, grant.refresh_token, max_age=grant.refresh_max_age, **_cookie())
    return r


def _cleared(r: Response) -> Response:
    r.delete_cookie(REFRESH_COOKIE, **_cookie())
    return r


def _from_the_app(request: Request) -> str | None:
    """Refresh and logout act on the cookie alone, so they also need X-Requested-With: a cross-site form or image
    cannot add a header, and a script on another origin needs a CORS preflight that only CORS_ORIGINS pass (and
    SameSite=Strict already keeps the cookie from other sites). Returns the refresh token, if it is one."""
    if not request.headers.get("x-requested-with"):
        raise HTTPException(403, "Missing X-Requested-With header")
    token = request.cookies.get(REFRESH_COOKIE)
    return token if token and len(token) <= 128 else None


@router.post("/auth/refresh")
def refresh(request: Request, db: Session = Depends(get_db)):
    """A new access token and refresh token for the one in the cookie, which is then used up. Every failure is 401
    and clears the cookie: the client signs in again."""
    token = _from_the_app(request)
    grant = service.refresh_session(db, token, _ip(request)) if token else None
    db.commit()  # the rotation, or the end of a session whose token was replayed
    if grant is None:
        return _cleared(JSONResponse({"detail": SESSION_ENDED}, status_code=401))
    return _granted(grant)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db)):
    """Ends this device's session (the one its refresh cookie belongs to) and clears the cookie. Other devices stay
    signed in (POST /auth/logout-all ends them all). Always 204, so it can be repeated."""
    token = _from_the_app(request)
    if token:
        service.end_session(db, token)
        db.commit()
    return _cleared(Response(status_code=204))


@router.post("/auth/logout-all", status_code=204)
def logout_all(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Ends every session of the caller, on every device: their access and refresh tokens stop working at once."""
    service.logout_everywhere(db, ctx)
    db.commit()
    return Response(status_code=204)


@router.post("/auth/password-reset/request", status_code=202)
def request_password_reset(body: ResetRequest, request: Request, background: BackgroundTasks):
    """Always the same answer, given before anything is looked up, so whether the address has an account shows
    neither in the answer nor in its timing. The link is made and emailed after the answer has been sent."""
    if not mail.sender().enabled:
        raise HTTPException(503, "Password reset by email is not configured; ask an administrator")
    ip = _ip(request)
    limits = {f"reset:email:{body.email[:254]}": settings.rate_reset_email,  # this address, from every IP
              f"reset:ip:{ip}": settings.rate_reset_ip}                       # this IP, any address
    if any(limiter.count(key, RESET_WINDOW) >= n for key, n in limits.items()):
        raise HTTPException(429, RESET_LIMITED)
    for key in limits:
        limiter.record(key, RESET_WINDOW)
    background.add_task(service.send_password_reset, body.email, ip)
    return {"detail": "If that address belongs to an active account, a reset link is on its way"}


@router.post("/auth/password-reset/confirm")
def confirm_password_reset(body: ResetConfirm, request: Request, db: Session = Depends(get_db)):
    """One answer for every link that does not work (unknown, spent, expired, user deactivated)."""
    ip = _ip(request)
    failures = f"reset:confirm-ip:{ip}"
    if limiter.count(failures, RESET_WINDOW) >= settings.rate_reset_ip:
        raise HTTPException(429, RESET_LIMITED)
    user = service.reset_password(db, body.token, body.password, ip)
    if user is None:
        db.rollback()
        limiter.record(failures, RESET_WINDOW)
        raise HTTPException(400, "This reset link is invalid or has expired")
    db.commit()
    limiter.clear(_lockout_key(user.email, ip))  # the mailbox's owner is not locked out from here any more
    return {"detail": "Password changed; sign in with the new password"}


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
