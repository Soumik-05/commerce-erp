"""Tenants, users, roles and permissions. Other modules check permissions with allowed() and read tenant
settings with tenant_settings(); nothing outside this module reads the tenants or users tables."""
import base64
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.core import mail
from app.core.audit import audit
from app.core.context import Ctx
from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.core.security import hash_password
from app.modules.finance import service as finance

from .models import LoginSession, PasswordResetToken, RefreshToken, Tenant, User

log = logging.getLogger("erp.identity")
RESET_MINUTES = 30
RESET_SUBJECT = "Reset your password"

PERMISSIONS = {
    "admin": {"*"},
    "purchaser": {"master.read", "purchase.write", "purchase.read", "inventory.read"},
    # decides on other people's POs (approve or reject); cannot create, receive or pay them
    "approver": {"master.read", "purchase.read", "purchase.approve"},
    "warehouse": {"master.read", "purchase.receive", "purchase.read", "inventory.read",
                  "production.write", "production.read"},
    "sales": {"master.read", "sales.write", "sales.read", "inventory.read"},
    "accountant": {"master.read", "finance.write", "reports.read", "inventory.read",
                   "purchase.read", "sales.read", "production.read"},
}


def allowed(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def role_names() -> list[str]:
    return sorted(PERMISSIONS)


def permissions_for(role: str) -> list[str]:
    """["*"] for a role that may do everything, else its permissions sorted."""
    perms = PERMISSIONS.get(role, set())
    return ["*"] if "*" in perms else sorted(perms)


@dataclass(frozen=True)
class TenantSettings:
    po_approval_threshold: Decimal
    gst_rate: Decimal


def tenant_settings(db: Session, tenant_id: int) -> TenantSettings:
    t = db.get(Tenant, tenant_id)
    return TenantSettings(t.po_approval_threshold, t.gst_rate)


def get_tenant(db: Session, tenant_id: int) -> Tenant | None:
    return db.get(Tenant, tenant_id)


def get_user(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def create_company(db: Session, company: str, email: str, password: str) -> tuple[Tenant, User]:
    """A new tenant with its chart of accounts and its first admin. The caller commits."""
    tenant = Tenant(name=company)
    db.add(tenant)
    db.flush()
    finance.seed_accounts(db, tenant.id)
    user = User(tenant_id=tenant.id, email=email, role="admin", password_hash=hash_password(password))
    db.add(user)
    return tenant, user


def create_user(db: Session, ctx: Ctx, email: str, role: str, password: str) -> User:
    user = User(tenant_id=ctx.tenant_id, email=email, role=role, password_hash=hash_password(password))
    db.add(user)
    db.flush()
    audit(db, ctx, "user", user.id, "create", {"role": role})
    return user


def deactivate_user(db: Session, ctx: Ctx, user: User) -> None:
    user.active = False  # takes effect immediately: the token's user is re-checked on every request
    end_sessions(db, user.tenant_id, user.id, "deactivated")
    audit(db, ctx, "user", user.id, "deactivate")


def _utc(dt: datetime) -> datetime:
    """SQLite returns naive datetimes; they are UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def token_revoked(user: User, issued_at: float | None) -> bool:
    """Whether a token issued at issued_at (its iat) no longer counts: a password reset ends every session that
    began before it. A token without an issue time (made before tokens had one) counts only while the user has never
    reset a password."""
    if user.password_changed_at is None:
        return False
    return issued_at is None or issued_at < _utc(user.password_changed_at).timestamp()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # the token is 256 random bits: a fast hash is enough


def _reset_email(user: User, company: str, token: str) -> mail.MailMessage:
    link = f"{mail.public_url()}/app/#/reset-password?token={token}"  # in the fragment: never sent to a server
    body = (f"Someone asked to reset the password of {user.email} at {company}.\n\n"
            f"To choose a new password, open this link within {RESET_MINUTES} minutes. It works once:\n\n"
            f"{link}\n\n"
            "A new password signs you out on every device. If you did not ask for this, ignore this email: your "
            "password stays as it is.\n")
    return mail.MailMessage(user.tenant_id, user.email, RESET_SUBJECT, body)


def send_password_reset(email: str, ip: str) -> None:
    """A background task, run after the answer to the request has been sent, so neither the answer nor its timing
    shows whether the address has an account. An active user gets a new link, valid once for RESET_MINUTES; any
    other address gets nothing. Uses a session of its own (the request's is gone) and never raises: a failure is
    logged, without the link."""
    try:
        with SessionLocal() as db:
            user = user_by_email(db, email)
            if not user or not user.active:
                return
            token, now = secrets.token_urlsafe(32), utcnow()
            db.add(PasswordResetToken(tenant_id=user.tenant_id, user_id=user.id, token_hash=_hash_token(token),
                                      created_at=now, expires_at=now + timedelta(minutes=RESET_MINUTES)))
            audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "password_reset_request", {"ip": ip})
            message = _reset_email(user, db.get(Tenant, user.tenant_id).name, token)
            db.commit()
        mail.sender().send(message)  # after the commit, so the link works by the time it arrives
    except Exception:
        log.exception("could not send a password reset email")


def reset_password(db: Session, token: str, password: str, ip: str) -> User | None:
    """Sets the password with a reset link's token, spends every open link of that user and ends every session
    that began before (token_revoked). None, with nothing changed, when the token is unknown, spent or expired or
    its user is deactivated. The caller commits."""
    found = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == _hash_token(token)))
    if found is None or found.used_at is not None or _utc(found.expires_at) <= utcnow():
        return None
    new_hash = hash_password(password)  # slow (bcrypt): done before taking the locks
    # The user row first, then the token row (fresh reads): two links of one user used at once wait for each other
    # here, and the second then finds itself spent, instead of each locking its own token and deadlocking.
    user = db.scalar(select(User).where(User.tenant_id == found.tenant_id, User.id == found.user_id)
                     .with_for_update().execution_options(populate_existing=True))
    row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.tenant_id == found.tenant_id,
                                                     PasswordResetToken.id == found.id)
                    .with_for_update().execution_options(populate_existing=True))
    now = utcnow()
    if row.used_at is not None or _utc(row.expires_at) <= now or not user.active:
        return None
    user.password_hash, user.password_changed_at = new_hash, now
    db.execute(update(PasswordResetToken)
               .where(PasswordResetToken.tenant_id == user.tenant_id, PasswordResetToken.user_id == user.id,
                      PasswordResetToken.used_at.is_(None))
               .values(used_at=now))
    end_sessions(db, user.tenant_id, user.id, "password_reset")
    audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "password_reset", {"ip": ip})
    return user


# ---- login sessions: one per login; every access token names one (sid) and works only while it is active.
# A session's refresh tokens form a chain: each is used once, and its successor is derived from it.
_SUCCESSOR_KEY = hmac.new(settings.secret_key.encode(), b"erp refresh-token successor", hashlib.sha256).digest()


@dataclass(frozen=True)
class Grant:
    """What a login or a refresh hands out. The same grant gives the same access token (issued_at is its iat)."""
    user: User
    session_id: int
    refresh_token: str      # for the cookie only, never a response body; the database keeps its hash
    refresh_max_age: int    # seconds it stays usable
    issued_at: datetime


def _successor(token: str) -> str:
    """The refresh token that follows this one: HMAC-SHA256 of it under a key derived from SECRET_KEY. Derived rather
    than stored, so a token presented again within the grace window gets the same successor back while the database
    holds only hashes. Without SECRET_KEY nobody can compute it, and whoever has that key can sign access tokens."""
    mac = hmac.new(_SUCCESSOR_KEY, token.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def _seconds(until: datetime, now: datetime) -> int:
    return max(0, int((_utc(until) - now).total_seconds()))


def _add_refresh(db: Session, session: LoginSession, token: str, now: datetime) -> RefreshToken:
    """A refresh token of the session, usable for REFRESH_IDLE_HOURS and never past the session's end."""
    row = RefreshToken(tenant_id=session.tenant_id, session_id=session.id, token_hash=_hash_token(token),
                       created_at=now,
                       expires_at=min(now + timedelta(hours=settings.refresh_idle_hours), _utc(session.expires_at)))
    db.add(row)
    return row


def start_session(db: Session, user: User) -> Grant:
    """A new session for a successful login, ending SESSION_MAX_DAYS after it, with its first refresh token (random).
    The caller commits."""
    now = utcnow()
    session = LoginSession(tenant_id=user.tenant_id, user_id=user.id, created_at=now,
                           expires_at=now + timedelta(days=settings.session_max_days))
    db.add(session)
    db.flush()
    token = secrets.token_urlsafe(32)
    row = _add_refresh(db, session, token, now)
    return Grant(user, session.id, token, _seconds(row.expires_at, now), now)


def _locked(db: Session, model, row_id: int):
    return db.scalar(select(model).where(model.id == row_id).with_for_update()
                     .execution_options(populate_existing=True))


def refresh_session(db: Session, token: str, ip: str) -> Grant | None:
    """Rotates a refresh token: marks it used and grants its successor. None when it does not work: unknown,
    expired, or its session or user has ended. A used token presented again within REFRESH_REUSE_GRACE_SECONDS of its
    rotation, while its successor is unused, gets that same successor and access token again (a lost response, two
    tabs at once). Any other reuse is theft: the whole session ends. The caller commits in every case.
    Locks the session, then the token (the order everywhere: user, session, token)."""
    found = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == _hash_token(token)))
    if found is None:
        return None
    session = _locked(db, LoginSession, found.session_id)
    row = _locked(db, RefreshToken, found.id)
    user, now = db.get(User, session.user_id), utcnow()
    if not (user and user.active and _live(session, user, now)):
        return None
    following = _successor(token)
    if row.used_at is None:
        if _utc(row.expires_at) <= now:
            return None  # unused for too long: over, not stolen
        row.used_at = now
        new = _add_refresh(db, session, following, now)
        return Grant(user, session.id, following, _seconds(new.expires_at, now), now)
    rotated_at = _utc(row.used_at)
    nxt = db.scalar(select(RefreshToken).where(RefreshToken.tenant_id == session.tenant_id,
                                               RefreshToken.session_id == session.id,
                                               RefreshToken.token_hash == _hash_token(following))
                    .with_for_update().execution_options(populate_existing=True))
    if (nxt is not None and nxt.used_at is None and _utc(nxt.expires_at) > now
            and now - rotated_at <= timedelta(seconds=settings.refresh_reuse_grace_seconds)):
        return Grant(user, session.id, following, _seconds(nxt.expires_at, now), rotated_at)
    session.revoked_at, session.revoked_reason = now, "reuse"
    audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "refresh_token_reuse",
          {"ip": ip, "session": session.id})
    log.warning("refresh token reused: session %s of user %s ended", session.id, user.id)
    return None


def end_session(db: Session, token: str) -> None:
    """Logout: ends the session this refresh token (used or not) belongs to. The caller commits."""
    found = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == _hash_token(token)))
    if found is None:
        return
    session = _locked(db, LoginSession, found.session_id)
    if session.revoked_at is None:
        session.revoked_at, session.revoked_reason = utcnow(), "logout"


def _live(session: LoginSession | None, user: User, now: datetime) -> bool:
    return (session is not None and session.tenant_id == user.tenant_id and session.user_id == user.id
            and session.revoked_at is None and _utc(session.expires_at) > now)


def session_active(db: Session, user: User, session_id: int) -> bool:
    """Whether the session an access token names is the user's own and neither ended nor expired."""
    return _live(db.get(LoginSession, session_id), user, utcnow())


def end_sessions(db: Session, tenant_id: int, user_id: int, reason: str) -> None:
    """Ends every active session of a user, and so every access and refresh token of theirs. The caller commits.
    Locks the user first, so two of these for one user queue up instead of locking sessions in different orders."""
    db.execute(select(User.id).where(User.tenant_id == tenant_id, User.id == user_id).with_for_update())
    db.execute(update(LoginSession)
               .where(LoginSession.tenant_id == tenant_id, LoginSession.user_id == user_id,
                      LoginSession.revoked_at.is_(None))
               .values(revoked_at=utcnow(), revoked_reason=reason))


def logout_everywhere(db: Session, ctx: Ctx) -> None:
    end_sessions(db, ctx.tenant_id, ctx.user_id, "logout_all")
    audit(db, ctx, "user", ctx.user_id, "logout_all")


def purge_sessions(db: Session, days: int) -> tuple[int, int]:
    """Deletes the login sessions that ended (revoked) or expired more than `days` ago, with their refresh tokens,
    and returns how many of each. An active session is never touched: with days >= 0 the cutoff is not later than
    now, and an ended or expired session never becomes active again. Used tokens of active sessions stay (a replay of
    one must still be caught). For the database owner (python -m app.maintenance purge-sessions): the app role
    cannot delete. Commits."""
    if days < 0:
        raise ValueError("days must be 0 or more")
    cutoff = utcnow() - timedelta(days=days)
    over = select(LoginSession.id).where(or_(LoginSession.revoked_at < cutoff, LoginSession.expires_at < cutoff))
    tokens = db.execute(delete(RefreshToken).where(RefreshToken.session_id.in_(over))).rowcount
    sessions = db.execute(delete(LoginSession).where(LoginSession.id.in_(over))).rowcount
    db.commit()
    return sessions, tokens
