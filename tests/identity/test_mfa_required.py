"""Two-factor authentication is required for admins and approvers (roadmap 0.2.3): without it they can do nothing but
enrol, a session opened without a code does not work for them, they cannot turn it off, and an admin can reset a
user's two-factor (audited), after which the user enrols again."""
import re

import sqlalchemy as sa

from app.core.audit import AuditLog
from app.core.db import SessionLocal
from app.core.security import create_token
from app.modules.identity import service as identity
from app.modules.identity.models import LoginSession, MfaFactor, User

from tests.conftest import BOTH_LIMITERS, enable_mfa, fresh_code, login, signup, user

EXPIRED = {"detail": "Sign-in expired; enter your password again"}
NEEDS_MFA = {"detail": "Two-factor authentication required; sign in again"}
ENDED = {"detail": "Session ended; sign in again"}


def password_step(client, email, password="supersecret1"):
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def user_id(email):
    with SessionLocal() as db:
        return db.scalar(sa.select(User.id).where(User.email == email))


def test_an_admin_without_two_factor_can_only_enrol(client):
    r = client.post("/auth/register-tenant", json={"company": "Acme Mfg", "email": "admin@acme.com",
                                                   "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    assert r.status_code == 201
    body = password_step(client, "admin@acme.com")
    assert set(body) == {"mfa", "mfa_token", "expires_in"} and body["mfa"] == "enrol"
    ticket = body["mfa_token"]
    with SessionLocal() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(LoginSession)) == 0       # no session at all
    assert client.get("/items", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401
    assert client.post("/auth/login/code", json={"mfa_token": ticket, "code": "123456"}).json() == EXPIRED
    r = client.post("/auth/login/enrol", json={"mfa_token": ticket})
    assert r.status_code == 200 and set(r.json()) == {"secret", "otpauth_uri"}
    secret = r.json()["secret"]
    code = fresh_code(secret)
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    r = client.post("/auth/login/enrol/confirm", json={"mfa_token": ticket, "code": wrong})
    assert r.status_code == 401 and r.json() == {"detail": "Incorrect code"}
    r = client.post("/auth/login/enrol/confirm", json={"mfa_token": ticket, "code": code})
    assert r.status_code == 200 and set(r.json()) == {"access_token", "token_type", "expires_in", "backup_codes"}
    assert len(r.json()["backup_codes"]) == 10 and "erp_refresh=" in r.headers["set-cookie"]
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": True, "required": True, "backup_codes_left": 10}
    assert client.get("/items", headers=h).status_code == 200
    r = client.post("/auth/login/enrol", json={"mfa_token": ticket})              # enrolled: no second setup
    assert r.status_code == 409 and r.json() == {"detail": "Two-factor authentication is already on"}
    assert password_step(client, "admin@acme.com")["mfa"] == "code"               # from now on: the code step
    with SessionLocal() as db:
        assert db.scalars(sa.select(LoginSession.mfa)).all() == [True]


def test_approvers_must_enrol_too_and_other_roles_need_not(client, world):
    for email, role in (("ap@acme.com", "approver"), ("wh@acme.com", "warehouse"), ("acc@acme.com", "accountant")):
        assert client.post("/users", headers=world["h"], json={"email": email, "password": "supersecret1",
                                                               "role": role}).status_code == 201
    assert password_step(client, "ap@acme.com")["mfa"] == "enrol"
    assert set(password_step(client, "wh@acme.com")) == {"access_token", "token_type", "expires_in"}
    h = login(client, "acc@acme.com")
    assert client.get("/auth/mfa", headers=h).json() == {"enabled": False, "required": False, "backup_codes_left": 0}


def test_a_session_opened_without_a_code_does_not_work_for_an_admin_or_approver(client, world):
    """Sessions from before two-factor was required, or of a user whose role became admin: refused on every
    request, and their refresh token ends them."""
    admin = user_id("admin@acme.com")
    with SessionLocal() as db:
        grant = identity.start_session(db, db.get(User, admin), mfa=False)
        db.commit()
        u = grant.user
        token = create_token(u.id, u.tenant_id, u.role, grant.session_id, grant.issued_at)
    r = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401 and r.json() == NEEDS_MFA
    client.cookies.clear()
    r = client.post("/auth/refresh", headers={"X-Requested-With": "XMLHttpRequest",
                                              "Cookie": f"erp_refresh={grant.refresh_token}"})
    assert r.status_code == 401 and r.json() == ENDED
    with SessionLocal() as db:
        assert db.get(LoginSession, grant.session_id).revoked_reason == "mfa_required"
    h = user(client, world, "p@acme.com", "purchaser")                           # a password-only session
    assert client.get("/me", headers=h).status_code == 200
    with SessionLocal() as db:
        db.execute(sa.update(User).where(User.email == "p@acme.com").values(role="approver"))
        db.commit()
    assert client.get("/me", headers=h).json() == NEEDS_MFA                      # now an approver: a code first
    assert client.get("/me", headers=world["h"]).status_code == 200              # the admin's own, with a code


def test_admins_and_approvers_cannot_turn_it_off(client, world):
    secret = client.mfa_secrets["admin@acme.com"]
    r = client.post("/auth/mfa/disable", headers=world["h"], json={"code": fresh_code(secret)})
    assert r.status_code == 403 and r.json() == {"detail": "Two-factor authentication is required for your role"}
    assert client.get("/auth/mfa", headers=world["h"]).json()["enabled"] is True
    other = user(client, world, "s@acme.com", "sales")                          # another role may
    secret, _ = enable_mfa(client, other)
    assert client.post("/auth/mfa/disable", headers=other, json={"code": fresh_code(secret)}).status_code == 204


def test_an_admin_resets_a_users_two_factor_and_the_user_enrols_again(client, world):
    h = user(client, world, "ap@acme.com", "approver")                          # enrols at its first sign-in
    old_secret, ap = client.mfa_secrets["ap@acme.com"], user_id("ap@acme.com")
    r = client.post(f"/users/{ap}/mfa/reset", headers=world["h"])
    assert r.status_code == 200 and r.json() == {"id": ap, "mfa": False}
    assert client.get("/me", headers=h).json() == ENDED                          # every session of theirs ended
    with SessionLocal() as db:
        f = db.scalars(sa.select(MfaFactor).where(MfaFactor.user_id == ap)).one()
        assert (f.revoked_reason, f.secret) == ("reset", None)
        entry = db.scalars(sa.select(AuditLog).where(AuditLog.action == "mfa_reset")).one()
    assert (entry.user_id, entry.entity, entry.entity_id) == (user_id("admin@acme.com"), "user", ap)
    body = password_step(client, "ap@acme.com")
    assert body["mfa"] == "enrol"                                                 # the old app's codes are no use
    assert client.post("/auth/login/code", json={"mfa_token": body["mfa_token"],
                                                 "code": fresh_code(old_secret)}).json() == EXPIRED
    r = client.post(f"/users/{ap}/mfa/reset", headers=world["h"])
    assert r.status_code == 409 and r.json() == {"detail": "Two-factor authentication is not set up for this user"}
    h = login(client, "ap@acme.com")                                              # enrols again
    assert client.get("/auth/mfa", headers=h).json()["enabled"] is True and client.mfa_secrets["ap@acme.com"] != old_secret


def test_only_an_admin_of_the_same_company_resets_and_not_their_own(client, world):
    other = user(client, world, "p@acme.com", "purchaser")
    admin, p = user_id("admin@acme.com"), user_id("p@acme.com")
    r = client.post(f"/users/{admin}/mfa/reset", headers=other)
    assert r.status_code == 403 and r.json() == {"detail": "Missing permission: users.write"}
    r = client.post(f"/users/{admin}/mfa/reset", headers=world["h"])
    assert r.status_code == 409 and r.json() == {"detail": "You cannot reset your own two-factor authentication"}
    h2 = signup(client, "Other Co", "boss@other.com")
    for target in (p, admin, 99999):
        r = client.post(f"/users/{target}/mfa/reset", headers=h2)
        assert r.status_code == 404 and r.json() == {"detail": "User not found"}
    assert client.get("/me", headers=world["h"]).status_code == 200


@BOTH_LIMITERS
def test_failed_codes_at_enrolment_are_rate_limited(client, limiter_backend):
    client.post("/auth/register-tenant", json={"company": "Acme Mfg", "email": "admin@acme.com",
                                               "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    ticket = password_step(client, "admin@acme.com")["mfa_token"]
    secret = client.post("/auth/login/enrol", json={"mfa_token": ticket}).json()["secret"]
    bad = f"{(int(fresh_code(secret)) + 1) % 10**6:06d}"
    codes = [client.post("/auth/login/enrol/confirm", json={"mfa_token": ticket, "code": bad}).status_code
             for _ in range(6)]
    assert codes == [401] * 5 + [429]
    r = client.post("/auth/login/enrol/confirm", json={"mfa_token": ticket, "code": fresh_code(secret)})
    assert r.status_code == 429


def test_the_enrolment_answers_an_otpauth_uri_for_the_company_and_the_email(client):
    client.post("/auth/register-tenant", json={"company": "Acme & Sons", "email": "admin@acme.com",
                                               "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    ticket = password_step(client, "admin@acme.com")["mfa_token"]
    r = client.post("/auth/login/enrol", json={"mfa_token": ticket}).json()
    assert re.fullmatch(r"otpauth://totp/Acme%20%26%20Sons:admin@acme\.com\?secret=[A-Z2-7]{32}&issuer=Acme%20%26%20Sons"
                        r"&algorithm=SHA1&digits=6&period=30", r["otpauth_uri"])
