"""python -m app.bootstrap: the first company and admin when signup is off; with BOOTSTRAP_TOTP_SECRET in the
environment (never on the command line) the admin starts with two-factor on, for the smoke test (roadmap 0.2.3)."""
import base64
import os
import re
import subprocess
import sys

import pytest
import sqlalchemy as sa

from app.core.audit import AuditLog
from app.core.db import SessionLocal
from app.modules.identity.models import User

from tests.conftest import (APP_DB_URL, COMPANY_GSTIN, REFUSED_SECRETS, ROOT, assert_secret_not_in, login,
                            login_response)

SECRET = base64.b32encode(b"0123456789abcdefghij").decode()   # 20 bytes, as the README's command makes them
BACKUP = re.compile(r"\b[0-9a-hjkmnp-tv-z]{4}(?:-[0-9a-hjkmnp-tv-z]{4}){3}\b")


def bootstrap(*args, gstin=COMPANY_GSTIN, **env):
    """python -m app.bootstrap company email password gstin (the GSTIN last, roadmap 1.4; None leaves it out)."""
    env = {**{k: v for k, v in os.environ.items() if k != "BOOTSTRAP_TOTP_SECRET"}, "DATABASE_URL": APP_DB_URL, **env}
    args = [*args, gstin] if gstin is not None else list(args)
    return subprocess.run([sys.executable, "-m", "app.bootstrap", *args], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=120)


def users():
    with SessionLocal() as db:
        return db.scalars(sa.select(User.email)).all()


def test_with_a_secret_from_the_environment_the_admin_starts_with_two_factor_on(client):
    typed = " ".join(SECRET[i:i + 4] for i in range(0, 32, 4)).lower()         # as an app may show it
    r = bootstrap("Smoke Co", "Smoke@Example.com", "smoke-password-123", BOOTSTRAP_TOTP_SECRET=typed)
    assert r.returncode == 0, r.stdout + r.stderr
    codes = BACKUP.findall(r.stdout)
    assert len(set(codes)) == 10 and SECRET not in r.stdout.upper().replace(" ", "")   # the secret is never printed
    assert "Created company 'Smoke Co' with admin smoke@example.com" in r.stdout
    client.mfa_secrets["smoke@example.com"] = SECRET
    h = login(client, "smoke@example.com", "smoke-password-123")                 # the code step, with that secret
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": True, "required": True, "backup_codes_left": 10}
    with SessionLocal() as db:
        assert db.scalars(sa.select(AuditLog.action).where(AuditLog.action == "mfa_enabled")).all() == ["mfa_enabled"]
    r = client.post("/auth/login", data={"username": "smoke@example.com", "password": "smoke-password-123"})
    r = client.post("/auth/login/code", json={"mfa_token": r.json()["mfa_token"], "code": codes[0]})
    assert r.status_code == 200                                                   # its backup codes work


def test_a_secret_pasted_with_a_line_break_works(client):
    """CI's SMOKE_TOTP_SECRET, pasted into GitHub through Notepad, arrives with a CR LF at the end."""
    r = bootstrap("Smoke Co", "smoke@example.com", "smoke-password-123", BOOTSTRAP_TOTP_SECRET=SECRET + "\r\n")
    assert r.returncode == 0, r.stdout + r.stderr
    client.mfa_secrets["smoke@example.com"] = SECRET
    h = login(client, "smoke@example.com", "smoke-password-123")
    assert client.get("/auth/mfa", headers=h).json()["enabled"] is True


@pytest.mark.parametrize("label", ["too short (10 bytes)", "invalid characters", "only whitespace"])
def test_a_bad_secret_is_refused_before_anything_is_created(client, label):
    bad, problem = REFUSED_SECRETS[label]
    r = bootstrap("Smoke Co", "smoke@example.com", "smoke-password-123", BOOTSTRAP_TOTP_SECRET=bad)
    assert r.returncode != 0
    assert r.stderr.strip() == (f"BOOTSTRAP_TOTP_SECRET must be a base32 secret of at least 20 bytes, but {problem}. "
                                f"See the README, \"Two-factor authentication\".")
    assert_secret_not_in(r.stderr, bad)
    assert users() == []


def test_without_a_secret_the_admin_enrols_at_the_first_sign_in(client):
    r = bootstrap("Acme Mfg", "admin@acme.com", "supersecret1", BOOTSTRAP_TOTP_SECRET="")  # empty: not set
    assert r.returncode == 0 and not BACKUP.search(r.stdout), r.stdout + r.stderr
    r = client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"})
    assert r.json()["mfa"] == "enrol"
    assert len(login_response(client, "admin@acme.com").json()["backup_codes"]) == 10


def test_the_company_gets_the_gstin_given_and_its_state(client):
    """Roadmap 1.4: the GSTIN is the 4th argument, checked like signup's; the state comes from it."""
    r = bootstrap("Acme Mfg", "admin@acme.com", "supersecret1", gstin=" 27aapfu0939f1zv ", BOOTSTRAP_TOTP_SECRET="")
    assert r.returncode == 0, r.stdout + r.stderr
    from app.modules.identity.models import Tenant
    with SessionLocal() as db:
        assert db.execute(sa.select(Tenant.gstin, Tenant.gst_state_code)).one() == (COMPANY_GSTIN, "27")


@pytest.mark.parametrize("gstin, says", [(None, "python -m app.bootstrap"),
                                         ("27AAPFU0939F1ZW", "This GSTIN's check character is wrong")])
def test_without_a_valid_gstin_nothing_is_created(client, gstin, says):
    r = bootstrap("Acme Mfg", "admin@acme.com", "supersecret1", gstin=gstin, BOOTSTRAP_TOTP_SECRET="")
    assert r.returncode != 0 and says in r.stderr, r.stdout + r.stderr
    assert users() == []
