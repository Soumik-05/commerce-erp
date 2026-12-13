from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Money, tenant_unique, tfk, utcnow


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    po_approval_threshold: Mapped[Decimal] = mapped_column(Money, default=Decimal("100000"))
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("18"))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (tenant_unique("users"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(default=True)
    # Set by a password reset: every token issued before it no longer works (service.token_revoked).
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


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
