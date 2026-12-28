"""Tenants, users, roles and permissions. Other modules check permissions with allowed() and read tenant
settings with tenant_settings(); nothing outside this module reads the tenants or users tables."""
import base64
import hashlib
import hmac
import logging
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import gst, mail
from app.core.audit import audit
from app.core.context import Ctx
from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.core.errors import DomainError, unique_violation
from app.core.security import hash_password
from app.modules.finance import service as finance

from . import mfa
from .models import LoginSession, MfaBackupCode, MfaFactor, PasswordResetToken, RefreshToken, Tenant, User

log = logging.getLogger("erp.identity")
RESET_MINUTES = 30
RESET_SUBJECT = "Reset your password"
INVITE_HOURS = 72
LAST_ADMIN = "A company needs at least one active admin"

PERMISSIONS = {
    "admin": {"*"},
    "purchaser": {"master.read", "purchase.write", "purchase.read", "inventory.read"},
    # decides on other people's POs (approve or reject); cannot create, receive or pay them
    "approver": {"master.read", "purchase.read", "purchase.approve"},
    "warehouse": {"master.read", "purchase.receive", "purchase.read", "inventory.read",
                  "production.write", "production.read"},
    "sales": {"master.read", "sales.write", "sales.read", "inventory.read"},
    # posting.reverse: undoes posted receipts, completions, shipments and payments, never their own (roadmap 0.2.6)
    "accountant": {"master.read", "finance.write", "reports.read", "inventory.read",
                   "purchase.read", "sales.read", "production.read", "posting.reverse"},
}


def allowed(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def may_reverse(ctx: Ctx, posted_by: Iterable[int | None]) -> bool:
    """Segregation of duties for reversals, as a yes or no: an admin may reverse any posting; anyone else neither one
    they made themselves nor one whose author is not recorded (journal entries before 0.2.6). ensure_may_reverse
    applies the same rule with its 403s."""
    if allowed(ctx.role, "*"):
        return True
    posted_by = set(posted_by)
    return ctx.user_id not in posted_by and None not in posted_by


def can_reverse(ctx: Ctx, posted_by: Iterable[int | None]) -> bool:
    """Whether this user may reverse a posting made by posted_by (roadmap 1.11, the screens' buttons): posting.reverse
    and may_reverse. A document's own state (posted, not reversed) is the caller's part; the reversal itself still
    checks everything again."""
    return allowed(ctx.role, "posting.reverse") and may_reverse(ctx, posted_by)


def ensure_may_reverse(ctx: Ctx, posted_by: Iterable[int | None]) -> None:
    """Segregation of duties for reversals: posted_by are the users who made the posting. Nobody but an admin reverses
    a posting they made themselves (403), nor one whose author is not recorded (journal entries before 0.2.6)."""
    posted_by = set(posted_by)
    if may_reverse(ctx, posted_by):
        return
    if ctx.user_id in posted_by:
        raise DomainError(403, "You cannot reverse your own posting")
    if None in posted_by:
        raise DomainError(403, "Only an admin can reverse a posting whose author is not recorded")


def role_names() -> list[str]:
    return sorted(PERMISSIONS)


def permissions_for(role: str) -> list[str]:
    """["*"] for a role that may do everything, else its permissions sorted."""
    perms = PERMISSIONS.get(role, set())
    return ["*"] if "*" in perms else sorted(perms)


@dataclass(frozen=True)
class TenantSettings:
    po_approval_threshold: Decimal
    bill_price_tolerance_pct: Decimal
    bill_price_tolerance_amount: Decimal
    gstin: str | None
    gst_state_code: str | None


def tenant_settings(db: Session, tenant_id: int) -> TenantSettings:
    t = db.get(Tenant, tenant_id)
    return TenantSettings(t.po_approval_threshold, t.bill_price_tolerance_pct, t.bill_price_tolerance_amount,
                          t.gstin, t.gst_state_code)


def checked_gstin(raw: str | None) -> str:
    """A company's GSTIN (roadmap 1.4) normalised (upper case, no spaces), or 422 naming what is wrong with it."""
    g = gst.normalise_gstin(raw) or ""
    problem = gst.gstin_problem(g)
    if problem:
        raise DomainError(422, problem, {"field": "gstin"})
    return g


COMPANY_SETTINGS = ("po_approval_threshold", "bill_price_tolerance_pct", "bill_price_tolerance_amount")
CENT = Decimal("0.01")


def company_settings(db: Session, tenant_id: int) -> dict:
    """The settings an admin may change (GET/PATCH /company/settings): the limits at 2 dp, and the GST registration
    (roadmap 1.4): GSTIN and its state code."""
    t = db.get(Tenant, tenant_id)
    return {**{k: Decimal(getattr(t, k)).quantize(CENT) for k in COMPANY_SETTINGS},
            "gstin": t.gstin, "gst_state_code": t.gst_state_code, "address": t.address}


def change_company_settings(db: Session, ctx: Ctx, changes: dict) -> dict:
    """Admin only (the router checks). Locks the company row, applies the changes and audits those that change a value,
    with the old and new values. A new GSTIN brings its state; the GSTIN is never removed (422)."""
    t = db.scalar(select(Tenant).where(Tenant.id == ctx.tenant_id).with_for_update()
                  .execution_options(populate_existing=True))
    done = {}
    if "gstin" in changes:
        raw = changes.pop("gstin")
        if raw is None:
            raise DomainError(422, "The company's GSTIN cannot be removed")
        g = checked_gstin(raw)
        for k, v in (("gstin", g), ("gst_state_code", gst.gstin_state(g))):
            if getattr(t, k) != v:
                done[k] = {"from": getattr(t, k), "to": v}
                setattr(t, k, v)
    if "address" in changes:                     # roadmap 1.5: as typed, ends trimmed; blank or null clears it
        new = (changes.pop("address") or "").strip() or None
        if t.address != new:
            done["address"] = {"from": t.address, "to": new}
            t.address = new
    for k, v in changes.items():
        old = Decimal(getattr(t, k)).quantize(CENT)
        if v.quantize(CENT) != old:
            setattr(t, k, v)
            done[k] = {"from": str(old), "to": str(v.quantize(CENT))}
    if done:
        db.flush()
        audit(db, ctx, "company", t.id, "settings", {"changes": done})
    return company_settings(db, ctx.tenant_id)


def get_tenant(db: Session, tenant_id: int) -> Tenant | None:
    return db.get(Tenant, tenant_id)


def get_user(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def user_emails(db: Session, tenant_id: int, user_ids: Iterable[int]) -> dict[int, str]:
    """{user id: email} of the company's users among user_ids (others are left out)."""
    ids = sorted(set(user_ids))
    if not ids:
        return {}
    return dict(db.execute(select(User.id, User.email).where(User.tenant_id == tenant_id, User.id.in_(ids))).all())


def user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


class EmailTaken(DomainError):
    """409: a user has this address already. Addresses are unique across every company."""
    def __init__(self):
        super().__init__(409, "Email already registered")


def _insert_user(db: Session, user: User) -> User:
    """Adds user. The check for the address before it locks nothing across companies, so a request that took the
    address meanwhile (a signup, another company's invitation) makes this insert break the unique email: that
    answers EmailTaken, as the check would have, never a 500 (R8)."""
    try:
        with db.begin_nested():
            db.add(user)
            db.flush()
    except IntegrityError as e:
        if unique_violation(e, "users_email_key", "users.email"):
            raise EmailTaken() from None
        raise
    return user


def create_company(db: Session, company: str, email: str, password: str, gstin: str) -> tuple[Tenant, User]:
    """A new tenant with its GST registration (roadmap 1.4: the GSTIN, 422 when not valid, and its state), its chart of
    accounts and its first admin. EmailTaken if the address has a user. The caller commits."""
    gstin = checked_gstin(gstin)
    if user_by_email(db, email):
        raise EmailTaken()
    tenant = Tenant(name=company, gstin=gstin, gst_state_code=gst.gstin_state(gstin))
    db.add(tenant)
    db.flush()
    finance.open_books(db, tenant.id)
    user = _insert_user(db, User(tenant_id=tenant.id, email=email, role="admin", password_hash=hash_password(password)))
    return tenant, user


def create_user(db: Session, ctx: Ctx, email: str, role: str, password: str) -> User:
    """A new user of the company with this password. Under the company lock, like every user change and invitation,
    so two of them for one address queue there and the second finds it taken (EmailTaken). Audited; the caller
    commits."""
    password_hash = hash_password(password)   # slow (bcrypt): before the lock
    _lock_for_change(db, ctx, None)
    if user_by_email(db, email):
        raise EmailTaken()
    user = _insert_user(db, User(tenant_id=ctx.tenant_id, email=email, role=role, password_hash=password_hash))
    audit(db, ctx, "user", user.id, "create", {"role": role})
    return user


def deactivate_user(db: Session, ctx: Ctx, user: User) -> None:
    """Under the company lock: refused if it would leave the company without an active admin (409) or if the caller
    is no longer an admin (403). The caller commits."""
    user = _lock_for_change(db, ctx, user.id)
    _keeps_an_admin(db, user, stays_admin=False)
    _still_may_manage_users(db, ctx)
    user.active = False  # takes effect immediately: the token's user is re-checked on every request
    end_sessions(db, user.tenant_id, user.id, "deactivated")
    audit(db, ctx, "user", user.id, "deactivate")


# ---- user admin (0.2.8). Changes to a company's users (role, deactivation, invitations) lock the company row first,
# then the user: two admins removing each other at once queue up, and the second finds the company without another
# admin (409). A request that was past its permission check when its own admin was removed finds that out too (403).
def _lock_for_change(db: Session, ctx: Ctx, user_id: int | None) -> User | None:
    db.execute(select(Tenant.id).where(Tenant.id == ctx.tenant_id).with_for_update())
    if user_id is None:
        return None
    user = db.scalar(select(User).where(User.tenant_id == ctx.tenant_id, User.id == user_id)
                     .with_for_update().execution_options(populate_existing=True))
    if user is None:
        raise DomainError(404, "User not found")
    return user


def _keeps_an_admin(db: Session, user: User, stays_admin: bool) -> None:
    """409 when user is an active admin who would stop being one and no other active admin is left."""
    if user.role != "admin" or not user.active or stays_admin:
        return
    others = db.scalar(select(func.count()).select_from(User).where(
        User.tenant_id == user.tenant_id, User.role == "admin", User.active, User.id != user.id))
    if not others:
        raise DomainError(409, LAST_ADMIN)


def _still_may_manage_users(db: Session, ctx: Ctx) -> None:
    """The caller, read again under the company lock, is still active and allowed users.write (403 otherwise)."""
    me = db.scalar(select(User).where(User.tenant_id == ctx.tenant_id, User.id == ctx.user_id)
                   .execution_options(populate_existing=True))
    if me is None or not me.active or not allowed(me.role, "users.write"):
        raise DomainError(403, "Missing permission: users.write")


def _check_role(role: str) -> None:
    if role not in PERMISSIONS:
        raise DomainError(422, f"Role must be one of {role_names()}")


def invite_pending(user: User) -> bool:
    return user.invited_at is not None and user.password_changed_at is None


def user_dict(db: Session, user: User) -> dict:
    return {"id": user.id, "email": user.email, "role": user.role, "active": user.active,
            "mfa": mfa_enabled(db, user), "invite_pending": invite_pending(user), "invited_at": user.invited_at}


def list_users(db: Session, tenant_id: int) -> list[dict]:
    """The company's users by email: role, active, two-factor on, and whether an invitation is still pending."""
    on = set(db.scalars(select(MfaFactor.user_id).where(MfaFactor.tenant_id == tenant_id, MfaFactor.revoked_at.is_(None),
                                                         MfaFactor.confirmed_at.is_not(None))))
    return [{"id": u.id, "email": u.email, "role": u.role, "active": u.active, "mfa": u.id in on,
             "invite_pending": invite_pending(u), "invited_at": u.invited_at}
            for u in db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.email))]


def change_role(db: Session, ctx: Ctx, user_id: int, role: str) -> User:
    """Another user's role (never one's own: 409). Their sessions end, so the new role applies at once (and a role
    that requires two-factor has them set it up at their next login); audited with the old and new role. The
    caller commits."""
    _check_role(role)
    user = _lock_for_change(db, ctx, user_id)
    if user.id == ctx.user_id:
        raise DomainError(409, "You cannot change your own role")
    if user.role == role:
        return user
    _keeps_an_admin(db, user, stays_admin=role == "admin")
    _still_may_manage_users(db, ctx)
    old, user.role = user.role, role
    end_sessions(db, user.tenant_id, user.id, "role_changed")
    audit(db, ctx, "user", user.id, "role_change", {"from": old, "to": role})
    return user


def _invite_link(db: Session, ctx: Ctx, user: User) -> mail.MailMessage:
    """Spends the user's open links and makes a new one, valid once for INVITE_HOURS, kept as a SHA-256 only; the
    email that carries it, to send after the commit."""
    now = utcnow()
    db.execute(update(PasswordResetToken).where(PasswordResetToken.tenant_id == user.tenant_id,
                                                PasswordResetToken.user_id == user.id,
                                                PasswordResetToken.used_at.is_(None)).values(used_at=now))
    token = secrets.token_urlsafe(32)
    db.add(PasswordResetToken(tenant_id=user.tenant_id, user_id=user.id, token_hash=_hash_token(token), created_at=now,
                              expires_at=now + timedelta(hours=INVITE_HOURS)))
    company, inviter = db.get(Tenant, user.tenant_id).name, db.get(User, ctx.user_id).email
    link = f"{mail.public_url()}/app/#/reset-password?token={token}&invite=1"   # in the fragment: never sent to a server
    body = (f"{inviter} has invited you to {company} as {user.role}.\n\n"
            f"To choose your password and sign in, open this link within {INVITE_HOURS} hours. It works once:\n\n"
            f"{link}\n\n"
            + ("Your role signs in with two-factor authentication: have an authenticator app on your phone ready for "
               "your first sign-in.\n\n" if mfa_required(user.role) else "")
            + "If you did not expect this, ignore this email.\n")
    return mail.MailMessage(user.tenant_id, user.email, f"You are invited to {company}", body)


def invite_user(db: Session, ctx: Ctx, email: str, role: str) -> tuple[User, mail.MailMessage]:
    """A new user of the company with no password anyone knows, and the email inviting them to choose one with a
    one-use link (the password reset link's handling: kept as a hash, spent on use). Audited. The caller commits,
    then sends the email."""
    _check_role(role)
    unusable = hash_password(secrets.token_urlsafe(32))   # slow (bcrypt): before the lock; nobody knows it
    _lock_for_change(db, ctx, None)
    _still_may_manage_users(db, ctx)
    if user_by_email(db, email):
        raise EmailTaken()
    user = _insert_user(db, User(tenant_id=ctx.tenant_id, email=email, role=role, password_hash=unusable,
                                 invited_at=utcnow()))
    audit(db, ctx, "user", user.id, "invite", {"role": role})
    return user, _invite_link(db, ctx, user)


def resend_invite(db: Session, ctx: Ctx, user_id: int) -> mail.MailMessage:
    """A new invitation link for a user who has not chosen a password yet; the earlier links stop working."""
    user = _lock_for_change(db, ctx, user_id)
    _still_may_manage_users(db, ctx)
    if not invite_pending(user):
        raise DomainError(409, "This user has already set a password")
    if not user.active:
        raise DomainError(409, "This user is deactivated")
    audit(db, ctx, "user", user.id, "invite_resend")
    return _invite_link(db, ctx, user)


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


def start_session(db: Session, user: User, mfa: bool = False) -> Grant:
    """A new session for a successful login, ending SESSION_MAX_DAYS after it, with its first refresh token (random).
    mfa: the login took a code too. The caller commits."""
    now = utcnow()
    session = LoginSession(tenant_id=user.tenant_id, user_id=user.id, created_at=now, mfa=mfa,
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
    if mfa_required(user.role) and not session.mfa:  # opened without a code (before 0.2.3, or a role changed since)
        session.revoked_at, session.revoked_reason = now, "mfa_required"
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


def session_problem(db: Session, user: User, session_id: int) -> str | None:
    """Why the session an access token names does not work, or None when it does: "ended" when it is not the user's
    own, ended or expired; "mfa" when the user's role requires two-factor and the session was opened without a code
    (before two-factor was required, or the role changed since)."""
    session = db.get(LoginSession, session_id)
    if not _live(session, user, utcnow()):
        return "ended"
    return "mfa" if mfa_required(user.role) and not session.mfa else None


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


# ---- two-factor authentication (roadmap 0.2.3): an authenticator app (TOTP) and 10 backup codes. Every change locks
# the user row first, then the factor (the order everywhere: user, factor, session, token), so one user's codes are
# checked one at a time: a code or a backup code cannot be used twice at once.
MFA_REQUIRED_ROLES = frozenset({"admin", "approver"})   # they enrol at their next login; they cannot turn it off
SETUP_MINUTES = 15       # a setup not confirmed by then must start again
BACKUP_CODES = 10
MFA_UNAVAILABLE = "Two-factor authentication is not available; ask an administrator"


class MfaProblem(Exception):
    """A two-factor request that cannot go ahead: the status and message to answer with."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def mfa_required(role: str) -> bool:
    return role in MFA_REQUIRED_ROLES


def _lock_user(db: Session, user: User) -> User:
    return db.scalar(select(User).where(User.tenant_id == user.tenant_id, User.id == user.id)
                     .with_for_update().execution_options(populate_existing=True))


def _live_factor(db: Session, user: User, lock: bool = False) -> MfaFactor | None:
    q = select(MfaFactor).where(MfaFactor.tenant_id == user.tenant_id, MfaFactor.user_id == user.id,
                                MfaFactor.revoked_at.is_(None))
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    return db.scalar(q)


def _revoke(factor: MfaFactor, reason: str, now: datetime) -> None:
    factor.revoked_at, factor.revoked_reason, factor.secret = now, reason, None   # no secret kept once revoked


def _backup_codes_left(db: Session, factor: MfaFactor) -> int:
    return db.scalar(select(func.count()).select_from(MfaBackupCode)
                     .where(MfaBackupCode.tenant_id == factor.tenant_id, MfaBackupCode.factor_id == factor.id,
                            MfaBackupCode.used_at.is_(None)))


def mfa_enabled(db: Session, user: User) -> bool:
    factor = _live_factor(db, user)
    return factor is not None and factor.confirmed_at is not None


def mfa_status(db: Session, user: User) -> dict:
    factor = _live_factor(db, user)
    on = factor is not None and factor.confirmed_at is not None
    return {"enabled": on, "required": mfa_required(user.role),
            "backup_codes_left": _backup_codes_left(db, factor) if on else 0}


def login_step(db: Session, user: User) -> str | None:
    """What a login with the right password still needs: "code" when the user has two-factor on, "enrol" when their
    role requires it and they have not set it up (they get no session before), else nothing."""
    if mfa_enabled(db, user):
        return "code"
    return "enrol" if mfa_required(user.role) else None


def begin_mfa_setup(db: Session, user: User) -> tuple[str, str]:
    """A new secret, kept pending (encrypted) until a code from the app confirms it; replaces a pending one. Returns
    the secret and its otpauth:// URI (for the QR code). The caller commits."""
    _lock_user(db, user)
    factor, now = _live_factor(db, user, lock=True), utcnow()
    if factor is not None and factor.confirmed_at is not None:
        raise MfaProblem(409, "Two-factor authentication is already on")
    if factor is not None:
        _revoke(factor, "replaced", now)
        db.flush()   # before the new row: one live factor per user (ux_mfa_factors_live)
    secret = mfa.new_secret()
    db.add(MfaFactor(tenant_id=user.tenant_id, user_id=user.id, created_at=now,
                     secret=mfa.keyring.encrypt(secret, user.tenant_id, user.id)))
    return secret, mfa.otpauth_uri(secret, db.get(Tenant, user.tenant_id).name, user.email)


def _secret(factor: MfaFactor) -> str:
    try:
        return mfa.keyring.decrypt(factor.secret, factor.tenant_id, factor.user_id)
    except ValueError:
        log.error("cannot decrypt the two-factor secret of user %s: its key is in neither MFA_ENCRYPTION_KEY nor "
                  "MFA_ENCRYPTION_KEYS_OLD", factor.user_id)
        raise MfaProblem(503, MFA_UNAVAILABLE)


def confirm_mfa_setup(db: Session, user: User, code: str) -> list[str] | None:
    """Turns two-factor on with a code from the app for the pending secret, and returns the 10 backup codes (shown
    this once). None, with nothing changed, when the code is wrong. The caller commits."""
    _lock_user(db, user)
    factor, now = _live_factor(db, user, lock=True), utcnow()
    if factor is not None and factor.confirmed_at is not None:
        raise MfaProblem(409, "Two-factor authentication is already on")
    if factor is None or _utc(factor.created_at) <= now - timedelta(minutes=SETUP_MINUTES):
        raise MfaProblem(400, "Setup expired; start again")
    step = mfa.matching_step(_secret(factor), code, mfa.clock(), factor.last_step) if mfa.is_totp_code(code) else None
    if step is None:
        return None
    factor.confirmed_at, factor.last_step = now, step
    return _turned_on(db, user, factor)


def _turned_on(db: Session, user: User, factor: MfaFactor) -> list[str]:
    """The new factor's backup codes (returned to show once, stored as hashes) and the audit entry."""
    codes = mfa.new_backup_codes(BACKUP_CODES)
    db.add_all(MfaBackupCode(tenant_id=factor.tenant_id, factor_id=factor.id, code_hash=mfa.backup_code_hash(c))
               for c in codes)
    audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "mfa_enabled")
    return codes


def given_totp_secret(text: str) -> str:
    """A TOTP secret someone holds (base32 of at least 20 bytes; whitespace, lowercase and missing padding are fine),
    as enrol_with_secret takes it. ValueError says why it is not one, by its lengths only, never the value."""
    return mfa.parse_secret(text)


def enrol_with_secret(db: Session, user: User, secret: str) -> list[str]:
    """Two-factor on at once with a secret the caller already holds (app.bootstrap, from the environment: the smoke
    test's admin); returns the backup codes. The caller commits."""
    db.flush()   # a user created in this transaction gets its id
    now = utcnow()
    factor = MfaFactor(tenant_id=user.tenant_id, user_id=user.id, created_at=now, confirmed_at=now,
                       secret=mfa.keyring.encrypt(secret, user.tenant_id, user.id))
    db.add(factor)
    db.flush()
    return _turned_on(db, user, factor)


def check_mfa_code(db: Session, user: User, code: str, ip: str) -> bool:
    """Whether code is the user's second factor, and spends it: a code from the app for a step after the last one
    accepted, or one of their unused backup codes (audited, with how many are left). The caller commits when True."""
    _lock_user(db, user)
    factor = _live_factor(db, user, lock=True)
    if factor is None or factor.confirmed_at is None:
        return False
    if mfa.is_totp_code(code):
        step = mfa.matching_step(_secret(factor), code, mfa.clock(), factor.last_step)
        if step is None:
            return False
        factor.last_step = step
        return True
    digest = mfa.backup_code_hash(code)
    spent = digest is not None and db.execute(
        update(MfaBackupCode).where(MfaBackupCode.tenant_id == factor.tenant_id, MfaBackupCode.factor_id == factor.id,
                                    MfaBackupCode.code_hash == digest, MfaBackupCode.used_at.is_(None))
        .values(used_at=utcnow())).rowcount == 1
    if spent:
        audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "mfa_backup_code_used",
              {"left": _backup_codes_left(db, factor), "ip": ip})
    return spent


def disable_mfa(db: Session, user: User, code: str, ip: str) -> bool:
    """Turns two-factor off, with a code (from the app or a backup code), for a role that does not require it. False,
    with nothing changed, when the code is wrong. The caller commits."""
    if mfa_required(user.role):
        raise MfaProblem(403, "Two-factor authentication is required for your role")
    if not mfa_enabled(db, user):
        raise MfaProblem(409, "Two-factor authentication is not on")
    if not check_mfa_code(db, user, code, ip):
        return False
    _revoke(_live_factor(db, user, lock=True), "disabled", utcnow())
    audit(db, Ctx(user.id, user.tenant_id, user.role), "user", user.id, "mfa_disabled")
    return True


def reset_mfa(db: Session, ctx: Ctx, user: User, detail: dict | None = None) -> bool:
    """Revokes the user's factor (on or pending) and ends every session of theirs; audited. They set two-factor up
    again, at their next login if their role requires it. False, with nothing changed, when they have none. The
    caller commits."""
    _lock_user(db, user)
    factor = _live_factor(db, user, lock=True)
    if factor is None:
        return False
    _revoke(factor, "reset", utcnow())
    end_sessions(db, user.tenant_id, user.id, "mfa_reset")
    audit(db, ctx, "user", user.id, "mfa_reset", detail)
    return True


def mark_session_mfa(db: Session, ctx: Ctx) -> None:
    """The request's session now counts as opened with a second factor (two-factor was just turned on in it)."""
    db.execute(update(LoginSession).where(LoginSession.tenant_id == ctx.tenant_id, LoginSession.id == ctx.session_id,
                                          LoginSession.user_id == ctx.user_id).values(mfa=True))


@dataclass
class MfaRotation:
    re_encrypted: int = 0
    current: int = 0              # already under the current key
    failed: list[str] = field(default_factory=list)   # emails of the users whose secret no configured key opens


def rotate_mfa_key(db: Session) -> MfaRotation:
    """Re-encrypts every stored two-factor secret (pending ones too) under the current MFA_ENCRYPTION_KEY; the old
    keys of MFA_ENCRYPTION_KEYS_OLD open them. A secret that no key opens is left as it is and its user listed. For
    the database owner (python -m app.maintenance rotate-mfa-key). Commits."""
    out = MfaRotation()
    factors = db.scalars(select(MfaFactor).where(MfaFactor.secret.is_not(None)).order_by(MfaFactor.id)
                         .with_for_update()).all()
    for factor in factors:
        if mfa.keyring.key_id(factor.secret) == mfa.keyring.current_id:
            out.current += 1
            continue
        try:
            secret = mfa.keyring.decrypt(factor.secret, factor.tenant_id, factor.user_id)
        except ValueError:
            out.failed.append(db.get(User, factor.user_id).email)
            continue
        factor.secret = mfa.keyring.encrypt(secret, factor.tenant_id, factor.user_id)
        out.re_encrypted += 1
    db.commit()
    return out
