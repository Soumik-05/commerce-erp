import os
from dataclasses import dataclass, field

DEFAULT_SECRET = "change-me-in-production"


@dataclass(frozen=True)
class Settings:
    env: str = os.getenv("ENV", "production")  # safe default; set ENV=dev locally
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./erp.db")
    secret_key: str = os.getenv("SECRET_KEY", DEFAULT_SECRET)
    # sessions (empty = unset): short access tokens, renewed with the refresh cookie
    token_minutes: int = int(os.getenv("TOKEN_MINUTES") or "15")            # an access token
    session_max_days: int = int(os.getenv("SESSION_MAX_DAYS") or "7")       # a login lasts at most this long
    refresh_idle_hours: int = int(os.getenv("REFRESH_IDLE_HOURS") or "12")  # an unused refresh token lasts this long
    # a rotated refresh token presented again this soon gets the same successor (a lost response), not theft
    refresh_reuse_grace_seconds: int = int(os.getenv("REFRESH_REUSE_GRACE_SECONDS") or "10")
    algorithm: str = "HS256"
    allow_signup: bool = os.getenv("ALLOW_SIGNUP", "false").lower() == "true"  # off unless set, in every ENV
    # login failures per 15 min: one email from one IP (the lockout), one IP for any email, and one email from
    # all IPs together (a higher ceiling, so a stranger cannot lock the owner out but distributed guessing is capped)
    rate_login_email_ip: int = int(os.getenv("RATE_LOGIN_EMAIL_IP", "5"))
    rate_login_ip: int = int(os.getenv("RATE_LOGIN_IP", "20"))
    rate_login_email: int = int(os.getenv("RATE_LOGIN_EMAIL", "50"))
    rate_register_ip: int = int(os.getenv("RATE_REGISTER", "5"))         # attempts / hour
    # password reset, per hour: requests for one address from all IPs (no mail-bombing a person), and requests from
    # one IP for any address (no sweeping), which also caps failed confirms from one IP
    rate_reset_email: int = int(os.getenv("RATE_RESET_EMAIL", "5"))
    rate_reset_ip: int = int(os.getenv("RATE_RESET_IP", "20"))
    cors_origins: tuple = tuple(o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip())
    max_body_bytes: int = int(os.getenv("MAX_BODY_BYTES", str(1024 * 1024)))  # request body; /imports/* has its own
    max_lines: int = 200
    # Email (app/core/mail.py): smtp | outbox | disabled. Required in production; outbox elsewhere when unset. An
    # empty value counts as unset, so compose can pass these through with empty defaults. Keep them in .env.
    email_backend: str = (os.getenv("EMAIL_BACKEND") or "").strip().lower()
    public_url: str = (os.getenv("PUBLIC_URL") or "").strip()   # where the UI is, for links in emails
    smtp_host: str = os.getenv("SMTP_HOST") or ""
    smtp_port: int = int(os.getenv("SMTP_PORT") or "0")         # 0: 587 for starttls, 465 for ssl
    smtp_username: str = os.getenv("SMTP_USERNAME") or ""
    smtp_password: str = field(default=os.getenv("SMTP_PASSWORD") or "", repr=False)
    smtp_from: str = os.getenv("SMTP_FROM") or ""               # e.g. ERP <no-reply@example.com>
    smtp_tls: str = (os.getenv("SMTP_TLS") or "starttls").strip().lower()   # starttls | ssl

    @property
    def is_production(self) -> bool:
        return self.env == "production"


settings = Settings()
# Fails in EVERY environment: a guessable key lets anyone forge admin tokens.
if settings.secret_key == DEFAULT_SECRET or len(settings.secret_key) < 32:
    raise RuntimeError("SECRET_KEY must be set and at least 32 characters (try: openssl rand -hex 32)")
# a lifetime below 1 would end every session as it starts: refuse instead of running broken
for _name, _value in (("TOKEN_MINUTES", settings.token_minutes), ("SESSION_MAX_DAYS", settings.session_max_days),
                      ("REFRESH_IDLE_HOURS", settings.refresh_idle_hours)):
    if _value < 1:
        raise RuntimeError(f"{_name} must be at least 1, not {_value}")
# a long window would let a stolen, already-rotated token through; 0 makes every reuse theft
if not 0 <= settings.refresh_reuse_grace_seconds <= 60:
    raise RuntimeError(f"REFRESH_REUSE_GRACE_SECONDS must be between 0 and 60, not {settings.refresh_reuse_grace_seconds}")
# the API sends credentials (the refresh cookie) to the origins listed: "*" would mean to every site
if "*" in settings.cors_origins:
    raise RuntimeError("CORS_ORIGINS must list the UI's origins, not *: the refresh cookie is sent with credentials")
