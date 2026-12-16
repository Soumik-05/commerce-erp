import logging
from contextlib import contextmanager

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core import mail, ratelimit
from app.core.config import settings
from app.core.context import Ctx
from app.core.db import get_db
from app.core.deps import AuthFirstRoute, current, require
from app.core.http import Idem, out
from app.core.idempotency import _run
from app.core.security import (MFA_TICKET_MINUTES, create_mfa_ticket, create_token, decode_mfa_ticket, hash_password,
                               verify_password)

from . import service
from .schemas import (CompanySettingsIn, InviteIn, MfaCode, MfaLoginCode, MfaToken, NewUser, RegisterTenant,
                      ResetConfirm, ResetRequest, RoleIn)

log = logging.getLogger("erp.identity")
router = APIRouter(tags=["auth"], route_class=AuthFirstRoute)
company = APIRouter(tags=["settings"], route_class=AuthFirstRoute)
LOGIN_WINDOW, REGISTER_WINDOW, RESET_WINDOW, INVITE_WINDOW = 900, 3600, 3600, 3600
DUMMY_HASH = hash_password("dummy-password-for-timing")  # equalises login time for unknown emails
RESET_LIMITED = "Too many reset requests; try again later"
REFRESH_COOKIE, SESSION_ENDED = "erp_refresh", "Session ended; sign in again"
TOO_MANY = "Too many failed attempts; try again later"
MFA_WINDOW, WRONG_CODE, MFA_EXPIRED = 900, "Incorrect code", "Sign-in expired; enter your password again"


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
    with ratelimit.attempt({f"reg:{_ip(request)}": settings.rate_register_ip}, REGISTER_WINDOW,
                           "Too many signups from this address", every=True):
        try:
            tenant, user = service.create_company(db, body.company, body.email, body.password, body.gstin)
        except service.EmailTaken:
            raise HTTPException(409, "Email already registered") from None   # this endpoint's shape: {"detail": ...}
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
    with ratelimit.attempt(limits, LOGIN_WINDOW, TOO_MANY) as attempt:
        user = service.user_by_email(db, email)
        ok = verify_password(form.password, user.password_hash if user else DUMMY_HASH)  # always one bcrypt check
        if not (user and ok and user.active):
            attempt.fail()
            raise HTTPException(401, "Incorrect email or password")
    ratelimit.clear(pair_key)  # not the per-email count: the owner logging in must not reset a guesser's ceiling
    step = service.login_step(db, user)
    if step:  # two-factor: no session yet, only proof that the password was right, for the next step
        return {"mfa": step, "mfa_token": create_mfa_ticket(user.id, user.tenant_id, step),
                "expires_in": MFA_TICKET_MINUTES * 60}
    grant = service.start_session(db, user)
    db.commit()
    return _granted(grant)


# ---- two-factor authentication (roadmap 0.2.3)
@contextmanager
def _mfa():
    try:
        yield
    except service.MfaProblem as e:
        raise HTTPException(e.status, e.detail)


def _ticket_user(db: Session, token: str, purpose: str):
    """The user an mfa_token from the password step names, while it is valid: unexpired, for this step, its user
    active and its password unchanged since; 401 otherwise."""
    try:
        claims = decode_mfa_ticket(token)
        user_id, tenant_id, issued_at = int(claims["sub"]), int(claims["tid"]), float(claims["iat"])
        user = service.get_user(db, user_id) if claims.get("purpose") == purpose else None
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        user = None
    if not (user and user.active and user.tenant_id == tenant_id and not service.token_revoked(user, issued_at)):
        raise HTTPException(401, MFA_EXPIRED)
    return user


def _code_attempt(user_id: int, ip: str):
    """Failed codes per 15 minutes: for this user from anywhere, and from this IP for anyone. A right code does not
    reset them: whoever has the password must not get more guesses each time the owner signs in."""
    return ratelimit.attempt({f"mfa:user:{user_id}": settings.rate_mfa_user, f"mfa:ip:{ip}": settings.rate_mfa_ip},
                             MFA_WINDOW, TOO_MANY)


def _wrong_code(attempt: ratelimit.Attempt) -> HTTPException:
    attempt.fail()
    return HTTPException(401, WRONG_CODE)


@router.post("/auth/login/code")
def login_code(body: MfaLoginCode, request: Request, db: Session = Depends(get_db)):
    """The second step of a login with two-factor on: a code from the app or a backup code."""
    user = _ticket_user(db, body.mfa_token, "code")
    with _code_attempt(user.id, _ip(request)) as attempt, _mfa():
        if not service.check_mfa_code(db, user, body.code, _ip(request)):
            raise _wrong_code(attempt)
    grant = service.start_session(db, user, mfa=True)
    db.commit()
    return _granted(grant)


@router.post("/auth/login/enrol")
def login_enrol(body: MfaToken, db: Session = Depends(get_db)):
    """An admin or approver without two-factor, at login: a new secret for their authenticator app."""
    user = _ticket_user(db, body.mfa_token, "enrol")
    with _mfa():
        secret, uri = service.begin_mfa_setup(db, user)
    db.commit()
    return {"secret": secret, "otpauth_uri": uri}


@router.post("/auth/login/enrol/confirm")
def login_enrol_confirm(body: MfaLoginCode, request: Request, db: Session = Depends(get_db)):
    """Turns two-factor on with a code from the app and starts the session; the backup codes come with it, once."""
    user = _ticket_user(db, body.mfa_token, "enrol")
    with _code_attempt(user.id, _ip(request)) as attempt, _mfa():
        codes = service.confirm_mfa_setup(db, user, body.code)
        if codes is None:
            raise _wrong_code(attempt)
    grant = service.start_session(db, user, mfa=True)
    db.commit()
    return _granted(grant, backup_codes=codes)


@router.get("/auth/mfa")
def mfa_status(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    return service.mfa_status(db, service.get_user(db, ctx.user_id))


@router.post("/auth/mfa/setup")
def mfa_setup(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """A new secret for an authenticator app; two-factor is on once /auth/mfa/confirm gets a code for it."""
    with _mfa():
        secret, uri = service.begin_mfa_setup(db, service.get_user(db, ctx.user_id))
    db.commit()
    return {"secret": secret, "otpauth_uri": uri}


@router.post("/auth/mfa/confirm")
def mfa_confirm(body: MfaCode, request: Request, ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Turns two-factor on with a code from the app; answers the backup codes, shown this once."""
    with _code_attempt(ctx.user_id, _ip(request)) as attempt, _mfa():
        codes = service.confirm_mfa_setup(db, service.get_user(db, ctx.user_id), body.code)
        if codes is None:
            raise _wrong_code(attempt)
    service.mark_session_mfa(db, ctx)
    db.commit()
    return {"backup_codes": codes}


@router.post("/auth/mfa/disable", status_code=204)
def mfa_disable(body: MfaCode, request: Request, ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Turns two-factor off, with a code; not for roles that require it."""
    with _code_attempt(ctx.user_id, _ip(request)) as attempt, _mfa():
        if not service.disable_mfa(db, service.get_user(db, ctx.user_id), body.code, _ip(request)):
            raise _wrong_code(attempt)
    db.commit()
    return Response(status_code=204)


def _cookie() -> dict:
    """The refresh cookie: never readable by scripts, sent only to /auth/* and never by another site; HTTPS only in
    production."""
    return {"path": "/auth", "httponly": True, "samesite": "strict", "secure": settings.is_production}


def _granted(grant: service.Grant, **extra) -> JSONResponse:
    """The access token in the body (the client keeps it in memory), the refresh token in the cookie only."""
    u = grant.user
    r = JSONResponse({"access_token": create_token(u.id, u.tenant_id, u.role, grant.session_id, grant.issued_at),
                      "token_type": "bearer", "expires_in": settings.token_minutes * 60, **extra})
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
    with ratelimit.attempt(limits, RESET_WINDOW, RESET_LIMITED, every=True):
        background.add_task(service.send_password_reset, body.email, ip)
    return {"detail": "If that address belongs to an active account, a reset link is on its way"}


@router.post("/auth/password-reset/confirm")
def confirm_password_reset(body: ResetConfirm, request: Request, db: Session = Depends(get_db)):
    """One answer for every link that does not work (unknown, spent, expired, user deactivated)."""
    ip = _ip(request)
    with ratelimit.attempt({f"reset:confirm-ip:{ip}": settings.rate_reset_ip}, RESET_WINDOW, RESET_LIMITED) as attempt:
        user = service.reset_password(db, body.token, body.password, ip)
        if user is None:
            db.rollback()
            attempt.fail()
            raise HTTPException(400, "This reset link is invalid or has expired")
        db.commit()
    ratelimit.clear(_lockout_key(user.email, ip))  # the mailbox's owner is not locked out from here any more
    return {"detail": "Password changed; sign in with the new password"}


@router.get("/users")
def list_users(ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    """The company's users: role, active, two-factor on, and whether an invitation is still pending."""
    return out(service.list_users(db, ctx.tenant_id))


def _invite(ctx: Ctx, db: Session, change) -> bool:
    """Makes an invitation (change(): the email, sent after the commit), at most RATE_INVITE_COMPANY an hour per
    company; a refused one is not counted. 503 when email is off. False when sending failed: the user is there, and
    the invitation can be sent again."""
    if not mail.sender().enabled:
        raise HTTPException(503, "Email is not set up, so invitations cannot be sent; add the user with a password instead")
    limit = {f"invite:company:{ctx.tenant_id}": settings.rate_invite_company}
    with ratelimit.attempt(limit, INVITE_WINDOW, "Too many invitations; try again later") as attempt:
        message = change()
        db.commit()
        attempt.fail()   # counted: an invitation was made
    try:
        mail.sender().send(message)
        return True
    except Exception:
        log.exception("could not send an invitation email")   # never the link: it is in the body only
        return False


@router.post("/users/invite", status_code=201)
def invite_user(body: InviteIn, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    """A new user, invited by email to choose their password with a link that works once within 72 hours.
    email_sent false: the user was added but the email could not be sent; send the invitation again."""
    made = {}

    def change():
        made["user"], message = service.invite_user(db, ctx, body.email, body.role)
        return message
    sent = _invite(ctx, db, change)
    return JSONResponse(status_code=201, content=out({**service.user_dict(db, made["user"]), "email_sent": sent}))


@router.post("/users/{user_id}/resend-invite")
def resend_invite(user_id: int, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    """A new invitation link for a user who has not chosen a password yet; the earlier link stops working."""
    sent = _invite(ctx, db, lambda: service.resend_invite(db, ctx, user_id))
    return {"id": user_id, "email_sent": sent}


@router.patch("/users/{user_id}")
def change_user_role(user_id: int, body: RoleIn, ctx: Ctx = Depends(require("users.write")),
                     db: Session = Depends(get_db)):
    """Another user's role; their sessions end so it applies at once. 409 for one's own role, or when it would leave
    the company without an active admin."""
    user = service.change_role(db, ctx, user_id, body.role)
    db.commit()
    return {"id": user.id, "email": user.email, "role": user.role, "active": user.active}


@router.post("/users", status_code=201)
def create_user(body: NewUser, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    if body.role not in service.role_names():
        raise HTTPException(422, f"Role must be one of {service.role_names()}")
    try:
        user = service.create_user(db, ctx, body.email, body.role, body.password)
    except service.EmailTaken:
        raise HTTPException(409, "Email already registered") from None   # this endpoint's shape: {"detail": ...}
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


@router.post("/users/{user_id}/mfa/reset")
def reset_user_mfa(user_id: int, ctx: Ctx = Depends(require("users.write")), db: Session = Depends(get_db)):
    """A user lost their authenticator app and backup codes: their two-factor goes and their sessions end; they set it
    up again (at their next login, for admins and approvers)."""
    user = service.get_user(db, user_id)
    if not user or user.tenant_id != ctx.tenant_id:
        raise HTTPException(404, "User not found")
    if user.id == ctx.user_id:
        raise HTTPException(409, "You cannot reset your own two-factor authentication")
    if not service.reset_mfa(db, ctx, user):
        raise HTTPException(409, "Two-factor authentication is not set up for this user")
    db.commit()
    return {"id": user.id, "mfa": False}


@router.get("/me")
def me(ctx: Ctx = Depends(current), db: Session = Depends(get_db)):
    """Who am I and what may I do: the UI uses this to show the right home screen."""
    user, tenant = service.get_user(db, ctx.user_id), service.get_tenant(db, ctx.tenant_id)
    return {"id": user.id, "email": user.email, "role": ctx.role, "company": tenant.name,
            "permissions": service.permissions_for(ctx.role)}


@company.get("/company/settings")
def company_settings(ctx: Ctx = Depends(require("company.settings")), db: Session = Depends(get_db)):
    """The company's PO approval limit and supplier bill price limits (admin only)."""
    return out(service.company_settings(db, ctx.tenant_id))


@company.patch("/company/settings")
def change_company_settings(b: CompanySettingsIn, ctx: Ctx = Depends(require("company.settings")),
                            db: Session = Depends(get_db), key: str | None = Idem):
    """Changes the settings given (admin only); each change is audited with its old and new values."""
    return _run(db, ctx, key, "company.settings",
                lambda: service.change_company_settings(db, ctx, b.model_dump(exclude_unset=True)), lambda d: d,
                b.model_dump_json(exclude_unset=True))
