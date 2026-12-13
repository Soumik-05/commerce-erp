"""Login sessions (roadmap 0.2.2): every login starts a session, its access tokens name it (sid), and every request
checks it, so ending a session ends its tokens at once."""
from datetime import timedelta

import jwt
import sqlalchemy as sa

from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.modules.identity import service as identity
from app.modules.identity.models import LoginSession

from tests.conftest import login, login_response, reset_token, user

ENDED = {"detail": "Session ended; sign in again"}


def claims(h):
    return jwt.decode(h["Authorization"].split()[1], settings.secret_key, algorithms=[settings.algorithm])


def bearer(c):
    return {"Authorization": "Bearer " + jwt.encode(c, settings.secret_key, algorithm=settings.algorithm)}


def sessions(user_id=None):
    with SessionLocal() as db:
        q = sa.select(LoginSession).order_by(LoginSession.id)
        return db.scalars(q.where(LoginSession.user_id == user_id) if user_id else q).all()


def me(client, h):
    return client.get("/me", headers=h)


def test_each_login_starts_a_session_that_its_access_token_names(client, world):
    w = world
    r = login_response(client, "admin@acme.com")   # the code step's answer starts the session
    body = r.json()
    assert set(body) == {"access_token", "token_type", "expires_in"} and body["token_type"] == "bearer"
    c = claims({"Authorization": f"Bearer {body['access_token']}"})
    assert body["expires_in"] == settings.token_minutes * 60 and round(c["exp"] - c["iat"], 3) == body["expires_in"]
    uid = me(client, w["h"]).json()["id"]
    rows = sessions(uid)
    assert len(rows) == 2 and c["sid"] == rows[-1].id and c["sid"] != claims(w["h"])["sid"]   # one per login
    assert all(s.revoked_at is None and s.expires_at - s.created_at == timedelta(days=7) for s in rows)


def test_a_token_without_a_session_or_with_someone_elses_is_refused(client, world):
    w = world
    ann = user(client, w, "ann@acme.com", "sales")
    no_sid = {k: v for k, v in claims(ann).items() if k != "sid"}         # e.g. issued before sessions existed
    assert me(client, bearer(no_sid)).status_code == 401
    theirs = {**claims(ann), "sid": claims(w["h"])["sid"]}                 # ann's token naming the admin's session
    assert me(client, bearer(theirs)).json() == ENDED
    assert me(client, bearer({**claims(ann), "sid": 999999})).json() == ENDED
    assert me(client, ann).status_code == 200


def test_access_tokens_carry_no_authority_beyond_the_user_row(client, world):
    w = world
    ann = user(client, w, "ann@acme.com", "sales")
    as_admin = bearer({**claims(ann), "role": "admin"})                    # validly signed, claims admin
    r = client.get("/reports/audit", headers=as_admin)
    assert r.status_code == 403 and r.json() == {"detail": "Missing permission: users.write"}
    assert me(client, as_admin).json()["role"] == "sales"


def test_logout_all_ends_every_session_of_that_user_only(client, world):
    w = world
    ann_phone, ann_desk = user(client, w, "ann@acme.com", "sales"), login(client, "ann@acme.com")
    bob = user(client, w, "bob@acme.com", "sales")
    r = client.post("/auth/logout-all", headers=ann_desk)
    assert r.status_code == 204 and r.content == b""
    for h in (ann_phone, ann_desk):
        r = me(client, h)
        assert r.status_code == 401 and r.json() == ENDED
    assert me(client, bob).status_code == 200 and me(client, w["h"]).status_code == 200
    ann_id = me(client, login(client, "ann@acme.com")).json()["id"]        # signing in again works
    assert [(s.revoked_reason, s.revoked_at is not None) for s in sessions(ann_id)] == [
        ("logout_all", True), ("logout_all", True), (None, False)]
    audit = client.get("/reports/audit", headers=w["h"]).json()
    assert (audit[0]["action"], audit[0]["entity_id"], audit[0]["user_id"]) == ("logout_all", ann_id, ann_id)
    assert client.post("/auth/logout-all").status_code == 401


def test_deactivation_ends_every_session(client, world):
    w = world
    ann_id = client.post("/users", headers=w["h"], json={"email": "ann@acme.com", "password": "supersecret1",
                                                          "role": "sales"}).json()["id"]
    login(client, "ann@acme.com"), login(client, "ann@acme.com")
    assert client.post(f"/users/{ann_id}/deactivate", headers=w["h"]).status_code == 200
    assert [s.revoked_reason for s in sessions(ann_id)] == ["deactivated", "deactivated"]


def test_a_password_reset_ends_every_session(client, world):
    w = world
    ann = user(client, w, "ann@acme.com", "sales")
    ann_id = me(client, ann).json()["id"]
    client.post("/auth/password-reset/request", json={"email": "ann@acme.com"})
    token = reset_token(client, w["h"], "ann@acme.com")
    assert client.post("/auth/password-reset/confirm", json={"token": token, "password": "brand-new-password-1"}
                       ).status_code == 200
    assert [s.revoked_reason for s in sessions(ann_id)] == ["password_reset"]
    assert me(client, login(client, "ann@acme.com", "brand-new-password-1")).status_code == 200


def test_a_session_ends_seven_days_after_login(client, world, monkeypatch):
    w = world
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(days=7) - timedelta(seconds=5))
    assert me(client, w["h"]).status_code == 200
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(days=7, seconds=1))
    assert me(client, w["h"]).json() == ENDED


def test_a_malformed_session_claim_is_401_not_500(client, world):
    c = claims(world["h"])
    for sid in (None, "abc", 2**40, -1, 0, 1.5, True, "1.0", "１"):  # 2**40 overflows a PostgreSQL integer
        assert me(client, bearer({**c, "sid": sid})).status_code == 401, sid
    assert me(client, bearer({**c, "sub": str(2**40)})).status_code == 401
