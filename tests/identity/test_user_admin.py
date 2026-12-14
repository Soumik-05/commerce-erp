"""User admin (roadmap 0.2.8): the company's users for its admins; invitations by email (a one-use link to choose a
password, kept as a SHA-256 only, valid 72 hours, sent again while pending, at most 20 an hour per company); role
changes; and the rule that a company keeps at least one active admin, for role changes and deactivation alike,
checked under a lock on the company so two admins removing each other at once cannot both succeed."""
import hashlib
import json
import re
import threading
from datetime import timedelta

import pytest
import sqlalchemy as sa

from app.core import mail
from app.core.config import settings
from app.core.context import Ctx
from app.core.db import SessionLocal, utcnow
from app.core.errors import DomainError
from app.modules.identity import service as identity
from app.modules.identity.models import PasswordResetToken, User

from tests.conftest import BOTH_LIMITERS, ON_PG, Gate, login, outbox, signup, user

CONFIRM, NEW_PW = "/auth/password-reset/confirm", "brand-new-password-1"
LAST_ADMIN = (409, "A company needs at least one active admin")
ROLES = ("purchaser", "approver", "warehouse", "sales", "accountant")


def users(client, h):
    r = client.get("/users", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def user_id(client, h, email):
    return next(u["id"] for u in users(client, h) if u["email"] == email)


def invite(client, h, email, role):
    r = client.post("/users/invite", headers=h, json={"email": email, "role": role})
    assert r.status_code == 201, r.text
    return r.json()


def invite_token(client, h, email, newest=0):
    """The token in the newest invitation email to email (newest=1: the one before), read from the outbox."""
    bodies = [e["body"] for e in outbox(client, h, email) if e["subject"].startswith("You are invited to")]
    return re.search(r"/app/#/reset-password\?token=([A-Za-z0-9_-]+)&invite=1", bodies[newest]).group(1)


def confirm(client, token, password=NEW_PW):
    return client.post(CONFIRM, json={"token": token, "password": password})


def refused(r, status, message):
    assert (r.status_code, r.json()) == (status, {"error": message, "detail": None}), r.text


def audit_rows(action):
    """(who, which user, detail) of the audit rows of action, oldest first (detail is JSON text on SQLite)."""
    with SessionLocal() as db:
        rows = db.execute(sa.text("SELECT user_id, entity_id, detail FROM audit_log WHERE action = :a ORDER BY id"),
                          {"a": action}).all()
    return [(who, what, json.loads(d) if isinstance(d, str) else d) for who, what, d in rows]


def test_admins_list_their_company_users_with_role_status_two_factor_and_pending_invitations(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    bob = client.post("/users", headers=w["h"], json={"email": "bob@acme.com", "password": "supersecret1",
                                                      "role": "accountant"}).json()["id"]
    assert client.post(f"/users/{bob}/deactivate", headers=w["h"]).status_code == 200
    invite(client, w["h"], "cat@acme.com", "warehouse")
    rows = users(client, w["h"])
    assert set(rows[0]) == {"id", "email", "role", "active", "mfa", "invite_pending", "invited_at"}
    assert [(u["email"], u["role"], u["active"], u["mfa"], u["invite_pending"], u["invited_at"] is not None) for u in rows] == [
        ("admin@acme.com", "admin", True, True, False, False), ("ann@acme.com", "sales", True, False, False, False),
        ("bob@acme.com", "accountant", False, False, False, False), ("cat@acme.com", "warehouse", True, False, True, True)]
    for role in ROLES:
        h = user(client, w, f"{role}2@acme.com", role)
        assert client.get("/users", headers=h).status_code == 403, role
    assert [u["email"] for u in users(client, signup(client, "Other Co", "boss@other.com"))] == ["boss@other.com"]


def test_an_invitation_emails_a_link_that_works_once_to_choose_a_password(client, world):
    w = world
    r = client.post("/users/invite", headers=w["h"], json={"email": "Cat@Acme.com", "role": "warehouse"})
    assert r.status_code == 201, r.text
    cat = r.json()
    assert {k: v for k, v in cat.items() if k not in ("id", "invited_at")} == {
        "email": "cat@acme.com", "role": "warehouse", "active": True, "mfa": False, "invite_pending": True, "email_sent": True}
    [email] = outbox(client, w["h"], "cat@acme.com")
    assert email["subject"] == "You are invited to Acme Mfg"
    assert "admin@acme.com" in email["body"] and "72 hours" in email["body"] and "two-factor" not in email["body"]
    token = invite_token(client, w["h"], "cat@acme.com")
    assert client.post("/auth/login", data={"username": "cat@acme.com", "password": "supersecret1"}).status_code == 401
    assert confirm(client, token).status_code == 200
    assert confirm(client, token, "another-password-2").status_code == 400          # once
    assert client.get("/me", headers=login(client, "cat@acme.com", NEW_PW)).json()["role"] == "warehouse"
    assert [u["invite_pending"] for u in users(client, w["h"]) if u["email"] == "cat@acme.com"] == [False]
    with SessionLocal() as db:                                                       # only a hash of the token is kept
        [row] = db.scalars(sa.select(PasswordResetToken).where(PasswordResetToken.user_id == cat["id"])).all()
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert row.expires_at - row.created_at == timedelta(hours=72)
        for table in ("password_reset_tokens", "users", "audit_log"):
            assert token not in str(db.execute(sa.text(f"SELECT * FROM {table}")).all()), table
    admin = user_id(client, w["h"], "admin@acme.com")
    assert audit_rows("invite") == [(admin, cat["id"], {"role": "warehouse"})]
    invite(client, w["h"], "dan@acme.com", "approver")                               # two-factor at the first sign-in
    assert "two-factor" in outbox(client, w["h"], "dan@acme.com")[0]["body"]


def test_an_invitation_expires_after_72_hours(client, world, monkeypatch):
    w = world
    invite(client, w["h"], "cat@acme.com", "sales")
    token = invite_token(client, w["h"], "cat@acme.com")
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(hours=72, seconds=1))
    assert confirm(client, token).status_code == 400
    monkeypatch.setattr(identity, "utcnow", utcnow)
    assert confirm(client, token).status_code == 200                                 # only the clock made it fail


def test_a_pending_invitation_can_be_sent_again_and_the_old_link_stops_working(client, world):
    w = world
    cat = invite(client, w["h"], "cat@acme.com", "sales")["id"]
    first = invite_token(client, w["h"], "cat@acme.com")
    r = client.post(f"/users/{cat}/resend-invite", headers=w["h"])
    assert (r.status_code, r.json()) == (200, {"id": cat, "email_sent": True})
    second = invite_token(client, w["h"], "cat@acme.com")
    assert second != first and invite_token(client, w["h"], "cat@acme.com", newest=1) == first
    assert confirm(client, first).status_code == 400                                 # spent by the new one
    other = signup(client, "Other Co", "boss@other.com")
    assert client.post(f"/users/{cat}/resend-invite", headers=other).status_code == 404
    assert confirm(client, second).status_code == 200
    refused(client.post(f"/users/{cat}/resend-invite", headers=w["h"]), 409, "This user has already set a password")
    user(client, w, "ann@acme.com", "sales")
    refused(client.post(f"/users/{user_id(client, w['h'], 'ann@acme.com')}/resend-invite", headers=w["h"]), 409,
            "This user has already set a password")
    dan = invite(client, w["h"], "dan@acme.com", "sales")["id"]
    assert client.post(f"/users/{dan}/deactivate", headers=w["h"]).status_code == 200
    refused(client.post(f"/users/{dan}/resend-invite", headers=w["h"]), 409, "This user is deactivated")
    assert audit_rows("invite_resend") == [(user_id(client, w["h"], "admin@acme.com"), cat, {})]


def test_invitations_need_an_admin_a_known_role_a_new_address_and_email(client, world, monkeypatch):
    w = world
    for role in ROLES:
        h = user(client, w, f"{role}@acme.com", role)
        assert client.post("/users/invite", headers=h, json={"email": "x@acme.com", "role": "sales"}).status_code == 403
        assert client.post("/users/1/resend-invite", headers=h).status_code == 403
    refused(client.post("/users/invite", headers=w["h"], json={"email": "x@acme.com", "role": "boss"}), 422,
            "Role must be one of ['accountant', 'admin', 'approver', 'purchaser', 'sales', 'warehouse']")
    for bad in ({"email": "not-an-email", "role": "sales"}, {"email": "x@acme.com"}, {"role": "sales"},
                {"email": "x@acme.com", "role": "sales", "password": "supersecret1"}):
        assert client.post("/users/invite", headers=w["h"], json=bad).status_code == 422, bad
    signup(client, "Other Co", "boss@other.com")
    for taken in ("sales@acme.com", "Boss@Other.com"):                               # any company: emails are unique
        refused(client.post("/users/invite", headers=w["h"], json={"email": taken, "role": "sales"}), 409,
                "Email already registered")
    monkeypatch.setattr(mail, "_sender", mail.DisabledSender())
    r = client.post("/users/invite", headers=w["h"], json={"email": "x@acme.com", "role": "sales"})
    assert (r.status_code, r.json()) == (503, {
        "detail": "Email is not set up, so invitations cannot be sent; add the user with a password instead"})
    assert "x@acme.com" not in [u["email"] for u in users(client, w["h"])]


@BOTH_LIMITERS
def test_at_most_20_invitations_an_hour_per_company(client, world, limiter_backend):
    w = world
    assert settings.rate_invite_company == 20
    cat = invite(client, w["h"], "cat@acme.com", "sales")["id"]
    for _ in range(18):
        assert client.post(f"/users/{cat}/resend-invite", headers=w["h"]).status_code == 200
    refused(client.post("/users/invite", headers=w["h"], json={"email": "cat@acme.com", "role": "sales"}), 409,
            "Email already registered")                                              # refused: not counted
    assert client.post(f"/users/{cat}/resend-invite", headers=w["h"]).status_code == 200      # the 20th
    for r in (client.post(f"/users/{cat}/resend-invite", headers=w["h"]),
              client.post("/users/invite", headers=w["h"], json={"email": "dan@acme.com", "role": "sales"})):
        assert (r.status_code, r.json()) == (429, {"detail": "Too many invitations; try again later"})
    assert "dan@acme.com" not in [u["email"] for u in users(client, w["h"])]
    invite(client, signup(client, "Other Co", "boss@other.com"), "eve@other.com", "sales")   # another company's own


def test_an_admin_changes_a_users_role_which_ends_their_sessions(client, world):
    w = world
    ann_h = user(client, w, "ann@acme.com", "sales")
    ann = user_id(client, w["h"], "ann@acme.com")
    r = client.patch(f"/users/{ann}", headers=w["h"], json={"role": "accountant"})
    assert (r.status_code, r.json()) == (200, {"id": ann, "email": "ann@acme.com", "role": "accountant", "active": True})
    assert client.get("/me", headers=ann_h).status_code == 401                       # signed out everywhere
    assert client.get("/me", headers=login(client, "ann@acme.com")).json()["role"] == "accountant"
    assert client.patch(f"/users/{ann}", headers=w["h"], json={"role": "accountant"}).status_code == 200   # no change
    admin = user_id(client, w["h"], "admin@acme.com")
    assert audit_rows("role_change") == [(admin, ann, {"from": "sales", "to": "accountant"})]
    assert client.patch(f"/users/{ann}", headers=w["h"], json={"role": "approver"}).status_code == 200
    assert client.get("/me", headers=login(client, "ann@acme.com")).json()["role"] == "approver"   # enrolled at login
    refused(client.patch(f"/users/{admin}", headers=w["h"], json={"role": "sales"}), 409, "You cannot change your own role")
    refused(client.patch(f"/users/{ann}", headers=w["h"], json={"role": "boss"}), 422,
            "Role must be one of ['accountant', 'admin', 'approver', 'purchaser', 'sales', 'warehouse']")
    for bad in ({}, {"role": "sales", "active": False}, {"role": None}):
        assert client.patch(f"/users/{ann}", headers=w["h"], json=bad).status_code == 422, bad
    refused(client.patch(f"/users/{ann}", headers=signup(client, "Other Co", "boss@other.com"), json={"role": "sales"}),
            404, "User not found")
    refused(client.patch("/users/999999", headers=w["h"], json={"role": "sales"}), 404, "User not found")
    for role in ROLES:
        h = user(client, w, f"{role}@acme.com", role)
        assert client.patch(f"/users/{ann}", headers=h, json={"role": "sales"}).status_code == 403, role


def test_a_company_keeps_an_active_admin_whatever_order_the_changes_come_in(client, world):
    """Only admins manage users and nobody removes their own admin role, so one by one an admin always remains; the
    rule matters when a request was already past its permission check when its admin was removed. The company lock
    makes such a request wait, and it then finds the company without another admin (409), or, when one remains,
    finds that its own admin is gone (403)."""
    w = world
    a = user_id(client, w["h"], "admin@acme.com")
    bob_h = user(client, w, "bob@acme.com", "admin")
    b = user_id(client, w["h"], "bob@acme.com")
    with SessionLocal() as db:
        tenant = db.get(User, a).tenant_id
    assert client.patch(f"/users/{a}", headers=bob_h, json={"role": "accountant"}).status_code == 200
    stale = Ctx(a, tenant, "admin")                                                  # a request of the first admin's
    for change in (lambda db: identity.change_role(db, stale, b, "sales"),
                   lambda db: identity.deactivate_user(db, stale, identity.get_user(db, b))):
        with SessionLocal() as db, pytest.raises(DomainError) as e:
            change(db)
        assert (e.value.status, e.value.message) == LAST_ADMIN
    assert client.post("/users", headers=bob_h, json={"email": "cy@acme.com", "password": "supersecret1",
                                                      "role": "admin"}).status_code == 201   # with another admin ...
    with SessionLocal() as db, pytest.raises(DomainError) as e:
        identity.change_role(db, stale, b, "sales")
    assert (e.value.status, e.value.message) == (403, "Missing permission: users.write")   # ... it is not one
    with SessionLocal() as db:
        assert db.get(User, b).role == "admin" and db.get(User, b).active


@pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL: row locks")
@pytest.mark.parametrize("first,second", [("demote", "demote"), ("deactivate", "deactivate"), ("demote", "deactivate")])
def test_two_admins_removing_each_other_at_once_leave_one_admin(client, world, first, second):
    w = world
    a = user_id(client, w["h"], "admin@acme.com")
    user(client, w, "bob@acme.com", "admin")
    b = user_id(client, w["h"], "bob@acme.com")
    with SessionLocal() as db:
        tenant = db.get(User, a).tenant_id
    results = {}

    def act(kind, actor, target):
        with SessionLocal() as db:
            try:
                if kind == "demote":
                    identity.change_role(db, Ctx(actor, tenant, "admin"), target, "sales")
                else:
                    identity.deactivate_user(db, Ctx(actor, tenant, "admin"), identity.get_user(db, target))
                db.commit()
                results[actor] = "ok"
            except DomainError as e:
                db.rollback()
                results[actor] = (e.status, e.message)
    # Each change, once checked, writes its user row: held there, at the gate, until the other one is waiting too. With
    # the company lock the other waits for the company, and checks after the first has committed; without it, both
    # would have checked against the same admins.
    gate = Gate("users", "UPDATE")
    threads = [threading.Thread(target=act, args=(first, a, b)), threading.Thread(target=act, args=(second, b, a))]
    for t in threads:
        t.start()
    gate.wait_for(2)
    gate.open()
    for t in threads:
        t.join(30)
    assert sorted(results.values(), key=str) == [LAST_ADMIN, "ok"], results
    with SessionLocal() as db:
        admins = db.scalars(sa.select(User.id).where(User.tenant_id == tenant, User.role == "admin", User.active)).all()
    assert len(admins) == 1
