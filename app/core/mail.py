"""Outgoing email. Code sends through sender(), the EmailSender that EMAIL_BACKEND names:
- outbox: saves each email in email_outbox and sends nothing (development and tests; an admin reads it at
  GET /dev/outbox). Never allowed in production: it would keep live reset links in the database.
- smtp: sends through SMTP_HOST; links in emails start with PUBLIC_URL.
- disabled: sends nothing, and a feature that needs email answers 503 instead (a deliberate choice, logged at startup).
Outside production EMAIL_BACKEND defaults to outbox; in production it must be set. The API checks the settings at
startup (main's lifespan) and refuses to start with any that build_sender() rejects, so a mistake shows at deploy
time, not at the first email."""
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Protocol

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .config import Settings, settings
from .db import Base, SessionLocal, utcnow

BACKENDS = ("smtp", "outbox", "disabled")
SMTP_TLS = {"starttls": 587, "ssl": 465}  # mode -> default port; there is no plain-text mode
DEV_PUBLIC_URL = "http://localhost:8000"


@dataclass(frozen=True)
class MailMessage:
    tenant_id: int
    to: str
    subject: str
    body: str  # plain text


class EmailSender(Protocol):
    enabled: bool

    def send(self, msg: MailMessage) -> None: ...


class OutboxEmail(Base):
    """Emails the outbox backend kept instead of sending (development and tests only)."""
    __tablename__ = "email_outbox"
    __table_args__ = (Index("ix_email_outbox_tenant_to", "tenant_id", "to_address"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    to_address: Mapped[str] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OutboxSender:
    """Saves the email in email_outbox, in a transaction of its own. No network."""
    enabled = True

    def send(self, msg: MailMessage) -> None:
        with SessionLocal() as db:
            db.add(OutboxEmail(tenant_id=msg.tenant_id, to_address=msg.to, subject=msg.subject, body=msg.body))
            db.commit()


class SmtpSender:
    """Sends over SMTP, encrypted from the start (ssl) or after STARTTLS, with the server's certificate checked."""
    enabled = True

    def __init__(self, host: str, port: int, username: str, password: str, from_address: str, tls: str,
                 timeout: float = 10.0):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.from_address, self.tls, self.timeout = from_address, tls, timeout

    def send(self, msg: MailMessage) -> None:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.from_address, msg.to, msg.subject
        m["Date"] = formatdate(usegmt=True)
        # a domain of our own: without one make_msgid looks up this host's name
        m["Message-ID"] = make_msgid(domain=parseaddr(self.from_address)[1].rpartition("@")[2])
        m.set_content(msg.body)
        context = ssl.create_default_context()
        if self.tls == "ssl":
            server = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context)
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        with server:
            if self.tls == "starttls":
                server.starttls(context=context)
            if self.username:
                server.login(self.username, self.password)
            server.send_message(m)


class DisabledSender:
    """EMAIL_BACKEND=disabled: callers check `enabled` and answer 503 rather than send."""
    enabled = False

    def send(self, msg: MailMessage) -> None:
        raise RuntimeError("Email is disabled (EMAIL_BACKEND=disabled)")


def build_sender(s: Settings) -> EmailSender:
    """The sender s names. ValueError, saying what to fix, for settings the API must refuse to start with."""
    backend = s.email_backend or ("" if s.is_production else "outbox")
    if not backend:
        raise ValueError("EMAIL_BACKEND must be set in production: smtp, or disabled to turn email off")
    if backend not in BACKENDS:
        raise ValueError(f"EMAIL_BACKEND must be one of {', '.join(BACKENDS)}, not {backend!r}")
    if backend == "outbox":
        if s.is_production:
            raise ValueError("EMAIL_BACKEND=outbox is not allowed in production: it keeps emails, reset links "
                             "included, in the database")
        return OutboxSender()
    if backend == "disabled":
        return DisabledSender()
    missing = [name for name, value in (("SMTP_HOST", s.smtp_host), ("SMTP_FROM", s.smtp_from),
                                        ("PUBLIC_URL", s.public_url)) if not value]
    if missing:
        raise ValueError(f"EMAIL_BACKEND=smtp needs {', '.join(missing)}")
    if s.smtp_tls not in SMTP_TLS:
        raise ValueError(f"SMTP_TLS must be starttls or ssl, not {s.smtp_tls!r}")
    if bool(s.smtp_username) != bool(s.smtp_password):
        raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must be set together")
    if "@" not in parseaddr(s.smtp_from)[1]:
        raise ValueError("SMTP_FROM must be an email address, e.g. ERP <no-reply@example.com>")
    if not s.public_url.startswith("https://" if s.is_production else ("https://", "http://")):
        raise ValueError("PUBLIC_URL must start with https://" + ("" if s.is_production else " or http://"))
    return SmtpSender(s.smtp_host, s.smtp_port or SMTP_TLS[s.smtp_tls], s.smtp_username, s.smtp_password,
                      s.smtp_from, s.smtp_tls)


_sender: EmailSender | None = None


def sender() -> EmailSender:
    """The configured sender, built on first use. Raises ValueError for bad settings; main's lifespan calls it at
    startup, so the API refuses to start rather than fail at the first email."""
    global _sender
    if _sender is None:
        _sender = build_sender(settings)
    return _sender


def public_url() -> str:
    """Where the UI is, for links in emails (PUBLIC_URL; required for smtp)."""
    return (settings.public_url or DEV_PUBLIC_URL).rstrip("/")


def list_outbox(db: Session, tenant_id: int, to: str | None, limit: int):
    """Newest first."""
    q = select(OutboxEmail).where(OutboxEmail.tenant_id == tenant_id)
    if to:
        q = q.where(OutboxEmail.to_address == to)
    return db.scalars(q.order_by(OutboxEmail.id.desc()).limit(limit))
