"""Two-factor authentication (roadmap 0.2.3) for a user who turns it on: codes from an authenticator app (TOTP,
RFC 6238), 10 backup codes, a two-step login, replayed codes refused, failed codes rate limited, and the secret
encrypted at rest under a key that can be rotated."""
import base64
import dataclasses
import hashlib
import re
from datetime import timedelta

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.core.audit import AuditLog
from app.core.db import SessionLocal, utcnow
from app.core.security import create_mfa_ticket
from app.main import app
from app.modules.identity import mfa
from app.modules.identity import router as auth
from app.modules.identity import service as identity
from app.modules.identity.models import LoginSession, MfaBackupCode, MfaFactor, User

from tests.conftest import BOTH_LIMITERS, enable_mfa, fresh_code, next_step, reset_token, user

WRONG = {"detail": "Incorrect code"}
EXPIRED = {"detail": "Sign-in expired; enter your password again"}
LIMITED = {"detail": "Too many failed attempts; try again later"}
KEY_A, KEY_B = "a1" * 32, "b2" * 32
BACKUP = re.compile(r"[0-9a-hjkmnp-tv-z]{4}(-[0-9a-hjkmnp-tv-z]{4}){3}")   # Crockford's base32: no i, l, o, u


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


def password_step(client, email="p@acme.com"):
    r = client.post("/auth/login", data={"username": email, "password": "supersecret1"})
    assert r.status_code == 200, r.text
    return r.json()


def code_step(client, ticket, code):
    return client.post("/auth/login/code", json={"mfa_token": ticket, "code": code})


def bearer(r):
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def audits(action, email="p@acme.com"):
    with SessionLocal() as db:
        uid = db.scalar(sa.select(User.id).where(User.email == email))
        return db.scalars(sa.select(AuditLog).where(AuditLog.action == action, AuditLog.entity_id == uid)
                          .order_by(AuditLog.id)).all()


def factors(db, email="p@acme.com"):
    """The factors of the purchaser (the admin has one too: two-factor is required for admins)."""
    uid = db.scalar(sa.select(User.id).where(User.email == email))
    return db.scalars(sa.select(MfaFactor).where(MfaFactor.user_id == uid).order_by(MfaFactor.id)).all()


@pytest.fixture
def purchaser(client, world):
    return user(client, world, "p@acme.com", "purchaser")


# ---- the code: what every authenticator app computes
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("at, code", [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                                      (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")])
def test_codes_match_the_rfc_6238_test_vectors(at, code):
    assert mfa.totp(RFC_SECRET, at, digits=8) == code
    assert mfa.totp(RFC_SECRET, at) == code[-6:]     # the 6 digits an app shows


# ---- the secret at rest
def test_a_secret_is_encrypted_names_its_key_and_opens_only_for_its_user():
    ring = mfa.Keyring(KEY_A)
    box = ring.encrypt("JBSWY3DPEHPK3PXP", 1, 2)
    version, kid, _ = box.split(":")
    assert version == "v1" and kid == ring.current_id and re.fullmatch(r"[0-9a-f]{8}", kid)
    assert "JBSWY3DPEHPK3PXP" not in box and box != ring.encrypt("JBSWY3DPEHPK3PXP", 1, 2)   # a new nonce each time
    assert ring.decrypt(box, 1, 2) == "JBSWY3DPEHPK3PXP"
    tampered = box[:-6] + ("AAAAAA" if not box.endswith("AAAAAA") else "BBBBBB")
    for bad, tenant, user_id in ((box, 1, 3), (box, 2, 2), (tampered, 1, 2), ("v2" + box[2:], 1, 2), ("junk", 1, 2)):
        with pytest.raises(ValueError):
            ring.decrypt(bad, tenant, user_id)         # another user's row, changed, or not ours: never opens


def test_after_a_rotation_an_old_key_still_opens_what_it_encrypted():
    box = mfa.Keyring(KEY_A).encrypt("JBSWY3DPEHPK3PXP", 1, 2)
    with pytest.raises(ValueError):
        mfa.Keyring(KEY_B).decrypt(box, 1, 2)                          # a key the server does not have
    rotated = mfa.Keyring(KEY_B, [KEY_A])
    assert rotated.decrypt(box, 1, 2) == "JBSWY3DPEHPK3PXP"            # MFA_ENCRYPTION_KEYS_OLD: decrypting only
    assert rotated.encrypt("x", 1, 2).split(":")[1] == mfa.Keyring(KEY_B).current_id != mfa.Keyring(KEY_A).current_id


# ---- turning it on
def test_turning_it_on_takes_a_code_from_the_app_and_gives_ten_backup_codes_once(client, purchaser):
    h = purchaser
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": False, "required": False, "backup_codes_left": 0}
    r = client.post("/auth/mfa/setup", headers=h)
    assert r.status_code == 200 and set(r.json()) == {"secret", "otpauth_uri"}
    secret = r.json()["secret"]
    assert re.fullmatch(r"[A-Z2-7]{32}", secret)                       # 160 random bits, base32
    assert r.json()["otpauth_uri"] == (f"otpauth://totp/Acme%20Mfg:p@acme.com?secret={secret}&issuer=Acme%20Mfg"
                                       "&algorithm=SHA1&digits=6&period=30")
    assert client.get("/auth/mfa", headers=h).json()["enabled"] is False      # not before a code confirms it
    code = fresh_code(secret)
    assert client.post("/auth/mfa/confirm", headers=h, json={"code": wrong(code)}).json() == WRONG
    r = client.post("/auth/mfa/confirm", headers=h, json={"code": code})
    assert r.status_code == 200 and set(r.json()) == {"backup_codes"}
    codes = r.json()["backup_codes"]
    assert len(set(codes)) == 10 and all(BACKUP.fullmatch(c) for c in codes)
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": True, "required": False, "backup_codes_left": 10}
    with SessionLocal() as db:                                         # an encrypted secret and hashes, nothing else
        f = factors(db)[0]
        assert f.secret.startswith(f"v1:{mfa.keyring.current_id}:") and secret not in f.secret
        assert mfa.keyring.decrypt(f.secret, f.tenant_id, f.user_id) == secret and f.confirmed_at is not None
        hashes = set(db.scalars(sa.select(MfaBackupCode.code_hash).where(MfaBackupCode.factor_id == f.id)))
    assert hashes == {hashlib.sha256(c.replace("-", "").encode()).hexdigest() for c in codes}
    assert [a.entity_id for a in audits("mfa_enabled")] == [f.user_id]
    r = client.post("/auth/mfa/setup", headers=h)                      # on: a new setup is refused
    assert r.status_code == 409 and r.json() == {"detail": "Two-factor authentication is already on"}
    me = client.get("/me", headers=h)
    assert me.status_code == 200                                       # this session goes on


def test_a_new_setup_replaces_a_pending_one_and_a_setup_expires(client, purchaser, monkeypatch):
    h = purchaser
    first = client.post("/auth/mfa/setup", headers=h).json()["secret"]
    second = client.post("/auth/mfa/setup", headers=h).json()["secret"]
    assert first != second
    assert client.post("/auth/mfa/confirm", headers=h, json={"code": fresh_code(first)}).json() == WRONG
    with SessionLocal() as db:
        rows = factors(db)
        assert [(r.revoked_reason, r.secret is None) for r in rows] == [("replaced", True), (None, False)]
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(minutes=16))
    r = client.post("/auth/mfa/confirm", headers=h, json={"code": fresh_code(second)})
    assert r.status_code == 400 and r.json() == {"detail": "Setup expired; start again"}
    monkeypatch.undo()
    third = client.post("/auth/mfa/setup", headers=h).json()["secret"]
    assert client.post("/auth/mfa/confirm", headers=h, json={"code": fresh_code(third)}).status_code == 200


def test_confirming_without_a_setup_is_refused(client, purchaser):
    r = client.post("/auth/mfa/confirm", headers=purchaser, json={"code": "123456"})
    assert r.status_code == 400 and r.json() == {"detail": "Setup expired; start again"}


# ---- signing in
def test_with_it_on_signing_in_takes_the_password_then_a_code(client, purchaser):
    secret, _ = enable_mfa(client, purchaser)
    with SessionLocal() as db:
        before = db.scalar(sa.select(sa.func.count()).select_from(LoginSession))
    r = client.post("/auth/login", data={"username": "p@acme.com", "password": "supersecret1"})
    body = r.json()
    assert r.status_code == 200 and set(body) == {"mfa", "mfa_token", "expires_in"}
    assert body["mfa"] == "code" and body["expires_in"] == 600
    assert "erp_refresh" not in r.headers.get("set-cookie", "")       # no session yet: no cookie, no row
    with SessionLocal() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(LoginSession)) == before
    r = code_step(client, body["mfa_token"], fresh_code(secret))
    assert r.status_code == 200 and set(r.json()) == {"access_token", "token_type", "expires_in"}
    assert "erp_refresh=" in r.headers["set-cookie"]
    assert client.get("/me", headers=bearer(r)).json()["email"] == "p@acme.com"
    with SessionLocal() as db:
        newest = db.scalars(sa.select(LoginSession).order_by(LoginSession.id.desc())).first()
        assert newest.mfa is True                                       # opened with a second factor
    assert client.post("/auth/login", data={"username": "p@acme.com", "password": "nope-nope-1"}).status_code == 401


def test_wrong_and_out_of_window_codes_fail(client, purchaser):
    secret, _ = enable_mfa(client, purchaser)
    ticket, now = password_step(client)["mfa_token"], next_step()
    assert code_step(client, ticket, wrong(mfa.totp(secret, now))).json() == WRONG
    for steps in (-2, 2):                                               # a minute out either way: no
        assert code_step(client, ticket, mfa.totp(secret, now + steps * mfa.STEP)).json() == WRONG
    assert code_step(client, ticket, mfa.totp(secret, now)).status_code == 200


def test_a_code_works_once_and_no_older_one_works_after_it(client, purchaser):
    secret, _ = enable_mfa(client, purchaser)
    now = next_step()
    assert code_step(client, password_step(client)["mfa_token"], mfa.totp(secret, now)).status_code == 200
    ticket = password_step(client)["mfa_token"]
    assert code_step(client, ticket, mfa.totp(secret, now)).json() == WRONG              # replayed
    assert code_step(client, ticket, mfa.totp(secret, now - mfa.STEP)).json() == WRONG  # the step before: too
    assert code_step(client, ticket, mfa.totp(secret, now + mfa.STEP)).status_code == 200  # the next (clock drift)
    assert code_step(client, password_step(client)["mfa_token"], mfa.totp(secret, now + mfa.STEP)).json() == WRONG


def test_each_backup_code_works_once_however_it_is_typed(client, purchaser):
    _, codes = enable_mfa(client, purchaser)
    assert code_step(client, password_step(client)["mfa_token"], codes[0]).status_code == 200
    assert code_step(client, password_step(client)["mfa_token"], codes[0]).json() == WRONG
    typed = " " + codes[1].upper().replace("-", " ") + " "
    assert code_step(client, password_step(client)["mfa_token"], typed).status_code == 200
    assert client.get("/auth/mfa", headers=purchaser).json()["backup_codes_left"] == 8
    assert [a.detail for a in audits("mfa_backup_code_used")] == [{"left": 9, "ip": "testclient"},
                                                                  {"left": 8, "ip": "testclient"}]


def test_an_mfa_token_is_not_an_access_token_nor_the_other_way_round(client, purchaser):
    secret, _ = enable_mfa(client, purchaser)
    ticket = password_step(client)["mfa_token"]
    assert client.get("/me", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401
    access = purchaser["Authorization"].split()[1]
    with SessionLocal() as db:
        f = factors(db)[0]
        uid, tid = f.user_id, f.tenant_id
    old = create_mfa_ticket(uid, tid, "code", issued_at=utcnow() - timedelta(minutes=11))
    for token in (access, "garbage", old, create_mfa_ticket(uid, tid, "enrol")):     # expired; another purpose
        assert code_step(client, token, fresh_code(secret)).json() == EXPIRED, token
    assert code_step(client, ticket, fresh_code(secret)).status_code == 200


def test_a_password_reset_or_a_deactivation_spends_open_mfa_tokens(client, world, purchaser):
    secret, _ = enable_mfa(client, purchaser)
    ticket = password_step(client)["mfa_token"]
    assert client.post("/auth/password-reset/request", json={"email": "p@acme.com"}).status_code == 202
    token = reset_token(client, world["h"], "p@acme.com")
    assert client.post("/auth/password-reset/confirm", json={"token": token, "password": "brand-new-pass1"}).status_code == 200
    assert code_step(client, ticket, fresh_code(secret)).json() == EXPIRED
    r = client.post("/auth/login", data={"username": "p@acme.com", "password": "brand-new-pass1"})
    assert r.json()["mfa"] == "code"                                    # a reset keeps two-factor on
    ticket = r.json()["mfa_token"]
    with SessionLocal() as db:
        uid = factors(db)[0].user_id
    assert client.post(f"/users/{uid}/deactivate", headers=world["h"]).status_code == 200
    assert code_step(client, ticket, fresh_code(secret)).json() == EXPIRED


@BOTH_LIMITERS
def test_failed_codes_are_rate_limited_per_user_and_a_right_code_does_not_reset_the_count(
        client, purchaser, limiter_backend):
    secret, _ = enable_mfa(client, purchaser)
    ticket, now = password_step(client)["mfa_token"], next_step()
    bad = wrong(mfa.totp(secret, now))
    assert [code_step(client, ticket, bad).status_code for _ in range(4)] == [401] * 4
    assert code_step(client, ticket, mfa.totp(secret, now)).status_code == 200      # the owner gets in
    assert code_step(client, ticket, bad).status_code == 401                         # the 5th failure
    r = code_step(client, ticket, fresh_code(secret))
    assert r.status_code == 429 and r.json() == LIMITED                              # even with the right code


@BOTH_LIMITERS
def test_failed_codes_are_rate_limited_per_ip(client, world, purchaser, monkeypatch, limiter_backend):
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, rate_mfa_ip=3))
    secret, _ = enable_mfa(client, purchaser)
    other = user(client, world, "q@acme.com", "sales")
    other_secret, _ = enable_mfa(client, other)
    bad = wrong(mfa.totp(secret, next_step()))
    assert [code_step(client, password_step(client)["mfa_token"], bad).status_code for _ in range(3)] == [401] * 3
    ticket = password_step(client, "q@acme.com")["mfa_token"]
    assert code_step(client, ticket, fresh_code(other_secret)).json() == LIMITED     # another user, same IP
    elsewhere = TestClient(app, client=("198.51.100.20", 50000))
    assert code_step(elsewhere, ticket, fresh_code(other_secret)).status_code == 200


# ---- turning it off
def test_turning_it_off_takes_a_fresh_code(client, purchaser):
    h = purchaser
    r = client.post("/auth/mfa/disable", headers=h, json={"code": "123456"})
    assert r.status_code == 409 and r.json() == {"detail": "Two-factor authentication is not on"}
    secret, codes = enable_mfa(client, h)
    now = next_step()
    assert code_step(client, password_step(client)["mfa_token"], mfa.totp(secret, now)).status_code == 200
    assert client.post("/auth/mfa/disable", headers=h, json={"code": mfa.totp(secret, now)}).json() == WRONG  # used
    assert client.post("/auth/mfa/disable", headers=h, json={"code": wrong(fresh_code(secret))}).json() == WRONG
    r = client.post("/auth/mfa/disable", headers=h, json={"code": fresh_code(secret)})
    assert r.status_code == 204
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": False, "required": False, "backup_codes_left": 0}
    assert "access_token" in password_step(client)                      # a password is enough again
    with SessionLocal() as db:
        f = factors(db)[0]
        assert (f.revoked_reason, f.secret) == ("disabled", None)       # the secret is gone
    assert [a.entity_id for a in audits("mfa_disabled")] == [f.user_id]
    secret, _ = enable_mfa(client, h)                                   # on again: the old backup codes are dead
    assert code_step(client, password_step(client)["mfa_token"], codes[0]).json() == WRONG


@BOTH_LIMITERS
def test_failed_codes_to_turn_it_off_are_rate_limited(client, purchaser, limiter_backend):
    secret, codes = enable_mfa(client, purchaser)
    bad = wrong(fresh_code(secret))
    assert [client.post("/auth/mfa/disable", headers=purchaser, json={"code": bad}).status_code
            for _ in range(6)] == [401] * 5 + [429]
    r = client.post("/auth/mfa/disable", headers=purchaser, json={"code": codes[0]})
    assert r.status_code == 429 and r.json() == LIMITED


def test_a_secret_under_a_key_the_server_does_not_have_answers_503(client, purchaser, monkeypatch, caplog):
    secret, _ = enable_mfa(client, purchaser)
    monkeypatch.setattr(mfa, "keyring", mfa.Keyring(KEY_B))             # MFA_ENCRYPTION_KEY changed, old key lost
    r = code_step(client, password_step(client)["mfa_token"], fresh_code(secret))
    assert r.status_code == 503 and r.json() == {"detail": "Two-factor authentication is not available; ask an administrator"}
    assert "cannot decrypt the two-factor secret" in caplog.text
