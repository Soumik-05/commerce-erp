import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import jwt
import pytest
import sqlalchemy as sa

from app.core.audit import AuditLog
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.idempotency import IdempotencyKey
from app.maintenance import purge_idempotency
from app.modules.identity import mfa
from app.modules.identity import service as identity
from app.modules.identity.models import LoginSession, MfaFactor, RefreshToken

from tests.conftest import APP_DB_URL, ROOT, enable_mfa, login, login_response, user


def test_purge_removes_only_old_idempotency_keys(client, world):
    old = datetime.now(timezone.utc) - timedelta(days=30)
    with SessionLocal() as db:
        admin = identity.user_by_email(db, "admin@acme.com")        # a key names a user of its company (R11)
        key = dict(tenant_id=admin.tenant_id, scope="s", user_id=admin.id, request_hash="h", response={})
        db.add_all([IdempotencyKey(key="old", created_at=old, **key), IdempotencyKey(key="new", **key)])
        db.commit()
        assert purge_idempotency(db, days=7) == 1
        assert [k.key for k in db.query(IdempotencyKey)] == ["new"]


# ---- purge-sessions: login sessions that ended or expired long ago, with their refresh tokens


def sign_in(client):
    """A new session of the admin: (Authorization headers, session id), with one refresh rotation (two tokens)."""
    r = login_response(client, "admin@acme.com")
    client.cookies.clear()
    cookie = r.headers["set-cookie"].split(";")[0]
    assert client.post("/auth/refresh", headers={"X-Requested-With": "x", "Cookie": cookie}).status_code == 200
    token = r.json()["access_token"]
    sid = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])["sid"]
    return {"Authorization": f"Bearer {token}"}, sid


def set_times(sid, **values):
    with SessionLocal() as db:
        db.execute(sa.update(LoginSession).where(LoginSession.id == sid).values(**values))
        db.commit()


def left():
    """{session id: refresh tokens left} for every session still in the database."""
    with SessionLocal() as db:
        ids = db.scalars(sa.select(LoginSession.id)).all()
        return {i: db.scalar(sa.select(sa.func.count()).where(RefreshToken.session_id == i)) for i in ids}


@pytest.fixture
def sessions(client, world):
    """Sessions in every state, named; times moved straight in the database (the test runs as the owner)."""
    now = datetime.now(timezone.utc)
    s = {name: sign_in(client) for name in ("logged_out_long_ago", "expired_long_ago", "logged_out_lately",
                                            "expired_lately", "active", "expired_long_ago_logged_out_lately")}
    set_times(s["logged_out_long_ago"][1], revoked_at=now - timedelta(days=40), revoked_reason="logout")
    set_times(s["expired_long_ago"][1], created_at=now - timedelta(days=47), expires_at=now - timedelta(days=40))
    set_times(s["logged_out_lately"][1], revoked_at=now - timedelta(days=10), revoked_reason="logout")
    set_times(s["expired_lately"][1], created_at=now - timedelta(days=17), expires_at=now - timedelta(days=10))
    set_times(s["expired_long_ago_logged_out_lately"][1], expires_at=now - timedelta(days=40),
              revoked_at=now - timedelta(days=10), revoked_reason="logout")   # it ended when it expired
    with SessionLocal() as db:   # the active session's first token was used long ago: still kept (reuse detection)
        db.execute(sa.update(RefreshToken).where(RefreshToken.session_id == s["active"][1], RefreshToken.used_at.isnot(None))
                   .values(created_at=now - timedelta(days=40), used_at=now - timedelta(days=40)))
        db.commit()
    return s


def test_purge_sessions_deletes_only_sessions_that_ended_long_enough_ago(client, world, sessions):
    s = {name: sid for name, (_, sid) in sessions.items()}
    before = left()
    with SessionLocal() as db:
        assert identity.purge_sessions(db, days=30) == (3, 6)   # three sessions, two refresh tokens each
    assert left() == {sid: n for sid, n in before.items()
                      if sid not in (s["logged_out_long_ago"], s["expired_long_ago"], s["expired_long_ago_logged_out_lately"])}
    for name in ("logged_out_lately", "expired_lately", "active"):
        assert left()[s[name]] == 2
    assert client.get("/me", headers=sessions["active"][0]).status_code == 200    # active sessions go on
    assert client.get("/me", headers=world["h"]).status_code == 200
    with SessionLocal() as db:   # again: nothing more to delete
        assert identity.purge_sessions(db, days=30) == (0, 0)


def test_purge_sessions_with_zero_days_still_never_touches_an_active_session(client, world, sessions):
    with SessionLocal() as db:
        assert identity.purge_sessions(db, days=0) == (5, 10)
    assert set(left()) == {sessions["active"][1], jwt.decode(world["h"]["Authorization"].split()[1], settings.secret_key,
                                                             algorithms=[settings.algorithm])["sid"]}
    assert client.get("/me", headers=sessions["active"][0]).status_code == 200
    with SessionLocal() as db, pytest.raises(ValueError, match="days must be 0 or more"):
        identity.purge_sessions(db, days=-1)   # a cutoff in the future would reach sessions that are still active


def maintenance(*args, **env):
    env = {**os.environ, "DATABASE_URL": APP_DB_URL, **env}   # the test runs as the database owner
    return subprocess.run([sys.executable, "-m", "app.maintenance", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def test_purge_sessions_command(client, world, sessions):
    r = maintenance("purge-sessions", "30")
    assert r.returncode == 0 and r.stdout.strip() == "deleted 3 sessions and 6 refresh tokens", r.stdout + r.stderr
    for bad in ([], ["-1"], ["thirty"]):   # the number of days is required, and 0 or more
        r = maintenance("purge-sessions", *bad)
        assert r.returncode != 0 and "purge-sessions <days>" in r.stderr, r.stderr
    assert len(left()) == 4


def test_purge_idempotency_refuses_a_negative_number_of_days(client, world):
    """A negative number would put the cutoff in the future: every key would go, even those clients may still retry
    with. The same rule and usage as purge-sessions; left out, the number of days is still 7."""
    with SessionLocal() as db:
        admin = identity.user_by_email(db, "admin@acme.com")
        db.add(IdempotencyKey(tenant_id=admin.tenant_id, scope="s", key="new", user_id=admin.id, request_hash="h",
                              response={}))
        db.commit()
        with pytest.raises(ValueError, match="days must be 0 or more"):
            purge_idempotency(db, days=-1)
        assert [k.key for k in db.query(IdempotencyKey)] == ["new"]
    for bad in (["-1"], ["seven"], ["1.5"], ["7", "8"]):
        r = maintenance("purge-idempotency", *bad)
        assert r.returncode != 0 and "purge-idempotency [days]" in r.stderr, r.stderr
    with SessionLocal() as db:
        assert [k.key for k in db.query(IdempotencyKey)] == ["new"]   # nothing was deleted
    r = maintenance("purge-idempotency")                               # left out: 7 days
    assert r.returncode == 0 and r.stdout.strip() == "deleted 0 keys", r.stdout + r.stderr
    r = maintenance("purge-idempotency", "0")                          # 0 is allowed: every key made before now
    assert r.returncode == 0 and r.stdout.strip() == "deleted 1 keys", r.stdout + r.stderr


# ---- rotate-mfa-key: two-factor secrets re-encrypted under the current MFA_ENCRYPTION_KEY
def secrets_by_key():
    with SessionLocal() as db:
        boxes = db.scalars(sa.select(MfaFactor.secret).where(MfaFactor.secret.is_not(None))).all()
    return sorted(b.split(":")[1] for b in boxes)


def test_rotate_mfa_key_re_encrypts_every_secret_under_the_new_key(client, world, monkeypatch):
    old, new = settings.mfa_encryption_key, "c3" * 32
    on = user(client, world, "p@acme.com", "purchaser")
    enable_mfa(client, on)
    pending = user(client, world, "q@acme.com", "sales")
    assert client.post("/auth/mfa/setup", headers=pending).status_code == 200     # pending secrets are kept too
    old_id, new_id = mfa.Keyring(old).current_id, mfa.Keyring(new).current_id
    assert secrets_by_key() == [old_id] * 3                  # with the admin's (required for admins)
    monkeypatch.setattr(mfa, "keyring", mfa.Keyring(new))
    r = client.post("/auth/login", data={"username": "p@acme.com", "password": "supersecret1"})
    assert client.post("/auth/login/code", json={"mfa_token": r.json()["mfa_token"], "code": "123456"}).status_code == 503
    r = maintenance("rotate-mfa-key", MFA_ENCRYPTION_KEY=new, MFA_ENCRYPTION_KEYS_OLD=old)
    assert r.returncode == 0 and r.stdout.strip() == "re-encrypted 3 secrets; 0 were under the current key", r.stdout + r.stderr
    assert secrets_by_key() == [new_id] * 3
    assert login(client, "p@acme.com")                  # the API with the new key only: codes work
    r = maintenance("rotate-mfa-key", MFA_ENCRYPTION_KEY=new, MFA_ENCRYPTION_KEYS_OLD=old)
    assert r.returncode == 0 and r.stdout.strip() == "re-encrypted 0 secrets; 3 were under the current key"


def test_rotate_mfa_key_names_the_users_whose_secret_no_key_opens(client, world):
    enable_mfa(client, user(client, world, "p@acme.com", "purchaser"))
    lost = mfa.Keyring(settings.mfa_encryption_key).current_id
    r = maintenance("rotate-mfa-key", MFA_ENCRYPTION_KEY="d4" * 32)  # the old key is not given
    assert r.returncode == 1 and r.stdout.strip() == "re-encrypted 0 secrets; 0 were under the current key"
    for email in ("admin@acme.com", "p@acme.com"):
        assert (f"cannot decrypt the two-factor secret of {email}: its key is in neither MFA_ENCRYPTION_KEY nor "
                "MFA_ENCRYPTION_KEYS_OLD") in r.stderr, r.stderr
    assert secrets_by_key() == [lost, lost]             # left as they were


# ---- reset-mfa: a locked-out user (lost phone and backup codes, or a lost MFA_ENCRYPTION_KEY), even the only admin
def test_reset_mfa_command_lets_a_locked_out_admin_enrol_again(client, world):
    r = maintenance("reset-mfa", "ADMIN@acme.com")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "two-factor authentication reset for admin@acme.com; they set it up again at their next sign-in"
    assert client.get("/me", headers=world["h"]).json() == {"detail": "Session ended; sign in again"}
    with SessionLocal() as db:
        entry = db.scalars(sa.select(AuditLog).where(AuditLog.action == "mfa_reset")).one()
        assert entry.detail == {"by": "app.maintenance"}
    r = client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"})
    assert r.json()["mfa"] == "enrol"
    r = maintenance("reset-mfa", "admin@acme.com")
    assert r.returncode == 1 and "admin@acme.com has no two-factor authentication to reset" in r.stderr
    r = maintenance("reset-mfa", "ghost@nowhere.com")
    assert r.returncode == 1 and "no user ghost@nowhere.com" in r.stderr
    for bad in ([], ["a@b.c", "d@e.f"]):
        r = maintenance("reset-mfa", *bad)
        assert r.returncode != 0 and "reset-mfa <email>" in r.stderr


def test_reset_mfa_command_for_a_role_that_does_not_require_it(client, world):
    enable_mfa(client, user(client, world, "p@acme.com", "purchaser"))
    r = maintenance("reset-mfa", "p@acme.com")
    assert r.returncode == 0 and r.stdout.strip() == ("two-factor authentication reset for p@acme.com; it stays off "
                                                      "until they turn it on again")
    assert "access_token" in client.post("/auth/login", data={"username": "p@acme.com",
                                                              "password": "supersecret1"}).json()
