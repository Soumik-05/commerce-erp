"""Outgoing email (roadmap 0.2.1): the sender EMAIL_BACKEND names, the checks the API starts with, SMTP, and the
development outbox with its admin-only reader."""
import dataclasses
import smtplib
import ssl

import pytest

from app.core import mail
from app.core.config import settings

from tests.conftest import login, run_py, user

SMTP = dict(email_backend="smtp", smtp_host="smtp.example.com", smtp_from="ERP <no-reply@example.com>",
            public_url="https://erp.example.com")


def build(env, **changes):
    return mail.build_sender(dataclasses.replace(settings, env=env, **changes))


# ---- which backend, and which settings are refused
@pytest.mark.parametrize("env,changes,kind", [
    ("dev", {"email_backend": ""}, mail.OutboxSender),           # the development and test default
    ("dev", {"email_backend": "outbox"}, mail.OutboxSender),
    ("dev", {"email_backend": "disabled"}, mail.DisabledSender),
    ("production", {"email_backend": "disabled"}, mail.DisabledSender),
    ("production", SMTP, mail.SmtpSender),
    ("dev", {**SMTP, "public_url": "http://localhost:5173"}, mail.SmtpSender),
], ids=["dev-default", "dev-outbox", "dev-disabled", "prod-disabled", "prod-smtp", "dev-smtp-http-url"])
def test_email_backend_names_the_sender(env, changes, kind):
    s = build(env, **changes)
    assert type(s) is kind and s.enabled is (kind is not mail.DisabledSender)


@pytest.mark.parametrize("env,changes,message", [
    ("production", {"email_backend": ""}, "EMAIL_BACKEND must be set in production: smtp, or disabled to turn email off"),
    ("production", {"email_backend": "outbox"}, "EMAIL_BACKEND=outbox is not allowed in production"),
    ("dev", {"email_backend": "sendgrid"}, "EMAIL_BACKEND must be one of smtp, outbox, disabled, not 'sendgrid'"),
    ("production", {**SMTP, "smtp_host": ""}, "EMAIL_BACKEND=smtp needs SMTP_HOST"),
    ("production", {**SMTP, "smtp_from": "", "public_url": ""}, "EMAIL_BACKEND=smtp needs SMTP_FROM, PUBLIC_URL"),
    ("production", {**SMTP, "smtp_tls": "none"}, "SMTP_TLS must be starttls or ssl, not 'none'"),
    ("production", {**SMTP, "smtp_username": "erp"}, "SMTP_USERNAME and SMTP_PASSWORD must be set together"),
    ("production", {**SMTP, "smtp_password": "pw"}, "SMTP_USERNAME and SMTP_PASSWORD must be set together"),
    ("production", {**SMTP, "smtp_from": "ERP mailer"}, "SMTP_FROM must be an email address"),
    ("production", {**SMTP, "public_url": "http://erp.example.com"}, "PUBLIC_URL must start with https://"),
    ("dev", {**SMTP, "public_url": "erp.example.com"}, "PUBLIC_URL must start with https:// or http://"),
], ids=["prod-unset", "prod-outbox", "unknown", "smtp-no-host", "smtp-no-from-url", "smtp-plain", "smtp-user-only",
        "smtp-password-only", "smtp-bad-from", "prod-http-url", "dev-bad-url"])
def test_bad_email_settings_are_refused(env, changes, message):
    with pytest.raises(ValueError) as e:
        build(env, **changes)
    assert str(e.value).startswith(message)


# ---- the API checks them at startup, in a fresh process per environment
STARTUP = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
           "with TestClient(app) as c:\n"
           "    print('health', c.get('/health').status_code)\n"
           "    print('outbox', c.get('/dev/outbox').status_code)\n")


def start_in_production(tmp_path, then="", **env):
    return run_py(STARTUP + then, ENV="production", SECRET_KEY="s" * 40,
                  DATABASE_URL=f"sqlite:///{tmp_path.as_posix()}/prod.db", **{"RATE_LIMIT_BACKEND": "memory", **env})


@pytest.mark.parametrize("env,message", [
    ({}, "Refusing to start: EMAIL_BACKEND must be set in production"),
    ({"EMAIL_BACKEND": "outbox"}, "Refusing to start: EMAIL_BACKEND=outbox is not allowed in production"),
    ({"EMAIL_BACKEND": "smtp", "SMTP_FROM": "no-reply@example.com", "PUBLIC_URL": "https://erp.example.com"},
     "Refusing to start: EMAIL_BACKEND=smtp needs SMTP_HOST"),
], ids=["unset", "outbox", "smtp-without-host"])
def test_production_api_refuses_to_start_with_bad_email_settings(tmp_path, env, message):
    r = start_in_production(tmp_path, **env)
    assert r.returncode != 0 and message in r.stderr, r.stdout + r.stderr[-1500:]


def test_production_api_starts_with_smtp_and_has_no_outbox(tmp_path):
    r = start_in_production(tmp_path, EMAIL_BACKEND="smtp", SMTP_HOST="smtp.example.com",
                            SMTP_FROM="no-reply@example.com", PUBLIC_URL="https://erp.example.com")
    assert r.returncode == 0 and r.stdout.split() == ["health", "200", "outbox", "404"], r.stdout + r.stderr[-1500:]
    assert "EMAIL_BACKEND" not in r.stderr   # nothing to warn about


def test_production_api_starts_with_email_disabled_and_says_so(tmp_path):
    reset = ("    r = c.post('/auth/password-reset/request', json={'email': 'ann@acme.com'})\n"
             "    print('reset', r.status_code, r.json()['detail'])\n")
    r = start_in_production(tmp_path, then=reset, EMAIL_BACKEND="disabled")
    assert r.returncode == 0 and r.stdout.splitlines() == [
        "health 200", "outbox 404",
        "reset 503 Password reset by email is not configured; ask an administrator"], r.stdout + r.stderr[-1500:]
    assert "WARNING erp Email is off (EMAIL_BACKEND=disabled)" in r.stderr


# ---- SMTP, with smtplib replaced: no network
class FakeSMTP:
    made: list = []

    def __init__(self, host, port, timeout=None, context=None):
        self.calls = [("connect", type(self).__name__, host, port, timeout, isinstance(context, ssl.SSLContext))]
        FakeSMTP.made.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append(("quit",))

    def starttls(self, context=None):
        self.calls.append(("starttls", isinstance(context, ssl.SSLContext)))

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def send_message(self, m):
        self.calls.append(("send", m))


class FakeSMTP_SSL(FakeSMTP):
    pass


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.made = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP_SSL)
    return FakeSMTP.made


def test_smtp_sends_one_message_after_starttls_and_login(fake_smtp):
    s = build("production", **SMTP, smtp_username="erp", smtp_password="app-password")
    s.send(mail.MailMessage(tenant_id=1, to="ann@acme.com", subject="Reset your password", body="Open this link"))
    [conn] = fake_smtp
    (_, m), = [c for c in conn.calls if c[0] == "send"]
    assert [c[:2] if c[0] == "send" else c for c in conn.calls] == [
        ("connect", "FakeSMTP", "smtp.example.com", 587, 10.0, False), ("starttls", True),
        ("login", "erp", "app-password"), ("send", m), ("quit",)]
    assert (m["From"], m["To"], m["Subject"]) == ("ERP <no-reply@example.com>", "ann@acme.com", "Reset your password")
    assert m.get_content().strip() == "Open this link" and m["Message-ID"].endswith("@example.com>") and m["Date"]


def test_smtp_over_ssl_on_its_own_port_without_login(fake_smtp):
    build("production", **SMTP, smtp_tls="ssl").send(mail.MailMessage(1, "ann@acme.com", "Hi", "Body"))
    [conn] = fake_smtp
    assert [c[0] for c in conn.calls] == ["connect", "send", "quit"]
    assert conn.calls[0] == ("connect", "FakeSMTP_SSL", "smtp.example.com", 465, 10.0, True)
    build("production", **SMTP, smtp_port=2525).send(mail.MailMessage(1, "ann@acme.com", "Hi", "Body"))
    assert fake_smtp[1].calls[0][3] == 2525


def test_disabled_sender_sends_nothing():
    with pytest.raises(RuntimeError, match="Email is disabled"):
        mail.DisabledSender().send(mail.MailMessage(1, "ann@acme.com", "Hi", "Body"))


# ---- the outbox: development and tests only, read by admins of the same company
def company(client, name, email):
    r = client.post("/auth/register-tenant", json={"company": name, "email": email, "password": "supersecret1",
                                                    "gstin": "27AAPFU0939F1ZV"})
    assert r.status_code == 201, r.text
    return r.json()["tenant_id"], login(client, email)


def test_outbox_keeps_emails_and_only_admins_of_that_company_read_them(client):
    assert type(mail.sender()) is mail.OutboxSender   # tests never send real email
    a_tenant, a = company(client, "Acme", "admin@acme.com")
    b_tenant, b = company(client, "Bravo", "admin@bravo.com")
    for tenant, to, subject in ((a_tenant, "ann@acme.com", "First"), (b_tenant, "bob@bravo.com", "Other company"),
                                (a_tenant, "carl@acme.com", "Second"), (a_tenant, "ann@acme.com", "Third")):
        mail.sender().send(mail.MailMessage(tenant, to, subject, f"Body of {subject}"))
    r = client.get("/dev/outbox", headers=a)
    assert r.status_code == 200
    assert [(e["to"], e["subject"], e["body"]) for e in r.json()] == [
        ("ann@acme.com", "Third", "Body of Third"), ("carl@acme.com", "Second", "Body of Second"),
        ("ann@acme.com", "First", "Body of First")]
    assert all(e["at"] and e["id"] for e in r.json())
    assert [e["subject"] for e in client.get("/dev/outbox?to=ANN@acme.com", headers=a).json()] == ["Third", "First"]
    assert [e["subject"] for e in client.get("/dev/outbox?limit=1", headers=a).json()] == ["Third"]
    assert [e["subject"] for e in client.get("/dev/outbox", headers=b).json()] == ["Other company"]
    sales = user(client, {"h": a}, "sales@acme.com", "sales")
    r = client.get("/dev/outbox", headers=sales)
    assert r.status_code == 403 and r.json() == {"detail": "Missing permission: outbox.read"}
    assert client.get("/dev/outbox").status_code == 401
    assert client.get("/dev/outbox?limit=500", headers=a).status_code == 422
