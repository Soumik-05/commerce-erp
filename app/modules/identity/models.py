from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Money, gst_state_check, one_of, pg_check, tenant_unique, tfk, utcnow
from app.core.gst import GSTIN_PATTERN


class Tenant(Base):
    """A company. Its settings: the PO approval limit for approvers (24 h per vendor), the price limits of a supplier
    bill line against its PO line (0.2.7: beyond either the bill is held for approval), and its GST registration (1.4;
    items carry their own GST rates)."""
    __tablename__ = "tenants"
    __table_args__ = (CheckConstraint("bill_price_tolerance_pct BETWEEN 0 AND 100", name="ck_tenants_bill_tolerance_pct"),
                      CheckConstraint("bill_price_tolerance_amount >= 0", name="ck_tenants_bill_tolerance_amount"),
                      gst_state_check("tenants", "gst_state_code"), pg_check(f"gstin ~ '{GSTIN_PATTERN}'", "ck_tenants_gstin"),
                      CheckConstraint("(gstin IS NULL) = (gst_state_code IS NULL) AND "
                                      "(gstin IS NULL OR gst_state_code = substr(gstin, 1, 2))", name="ck_tenants_gstin_state"))
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    po_approval_threshold: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    bill_price_tolerance_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("2"), server_default="2")
    bill_price_tolerance_amount: Mapped[Decimal] = mapped_column(Money, default=Decimal("500"), server_default="500")
    # GST registration (roadmap 1.4): the GSTIN and its state (its first two digits). Required at signup and bootstrap;
    # companies from before 1.4 set it in the company settings before their next sales order or supplier bill.
    gstin: Mapped[str | None] = mapped_column(String(15), nullable=True)
    gst_state_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    # postal address, as typed (roadmap 1.5: a tax invoice names the supplier's; invoices freeze it), optional
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)


ROLES = ("admin", "purchaser", "approver", "warehouse", "sales", "accountant")   # service.PERMISSIONS has one each


class User(Base):
    __tablename__ = "users"
    __table_args__ = (tenant_unique("users"), one_of("users", "role", ROLES))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True)
    # Set by a password reset: every token issued before it no longer works (service.token_revoked).
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when an admin invited the user by email (0.2.8): until they choose a password with the link
    # (password_changed_at) the invitation is pending and the account has no password anyone knows.
    invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordResetToken(Base):
    """One emailed reset link. Only a SHA-256 of its random token is kept. It works once, until expires_at, and only
    for an active user; a reset spends every open link of that user (used_at)."""
    __tablename__ = "password_reset_tokens"
    __table_args__ = (tfk("password_reset_tokens", "user_id", "users"),
                      Index("ix_password_reset_tokens_user", "tenant_id", "user_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(Integer)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginSession(Base):
    """One login (a refresh-token family). Every access token names its session (sid) and works only while the
    session does: until expires_at, a fixed time after login, or until revoked (logout, logout_all, reuse,
    password_reset, deactivated)."""
    __tablename__ = "login_sessions"
    __table_args__ = (tfk("login_sessions", "user_id", "users"), tenant_unique("login_sessions"),
                      Index("ix_login_sessions_user", "tenant_id", "user_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(20))
    # opened with a second factor (a code), not with the password alone
    mfa: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class RefreshToken(Base):
    """A refresh token of a login session, kept as a SHA-256 only. Each is used once: used_at is when it was rotated.
    Its successor is derived from it (identity.service._successor), so a token presented again within the grace
    window can be given that same successor, which only its hash records."""
    __tablename__ = "refresh_tokens"
    __table_args__ = (tfk("refresh_tokens", "session_id", "login_sessions"),
                      Index("ix_refresh_tokens_session", "tenant_id", "session_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    session_id: Mapped[int] = mapped_column(Integer)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MfaFactor(Base):
    """A user's authenticator app: its TOTP secret, encrypted (mfa.Keyring). Pending from setup until a code confirms
    it (confirmed_at); live until revoked (revoked_reason: replaced by a new setup, disabled, reset), and a revoked
    factor keeps no secret. At most one live factor per user. last_step is the last 30-second step whose code was
    accepted: a code works once, and no older code after it."""
    __tablename__ = "mfa_factors"
    __table_args__ = (tfk("mfa_factors", "user_id", "users"), tenant_unique("mfa_factors"),
                      Index("ux_mfa_factors_live", "tenant_id", "user_id", unique=True,
                            postgresql_where=text("revoked_at IS NULL"), sqlite_where=text("revoked_at IS NULL")))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(Integer)
    secret: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(20))
    last_step: Mapped[int | None] = mapped_column(BigInteger)


class MfaBackupCode(Base):
    """One of a factor's 10 backup codes, kept as a SHA-256 only (mfa.backup_code_hash). Works once (used_at), and
    only while its factor is live."""
    __tablename__ = "mfa_backup_codes"
    __table_args__ = (tfk("mfa_backup_codes", "factor_id", "mfa_factors"),
                      Index("ix_mfa_backup_codes_factor", "tenant_id", "factor_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    factor_id: Mapped[int] = mapped_column(Integer)
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
