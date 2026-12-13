"""Rotating refresh tokens (roadmap 0.2.2): an httpOnly cookie, one chain per login session, each token used once.
A token presented again within REFRESH_REUSE_GRACE_SECONDS of its rotation (a response lost on a flaky network)
gets the same successor back; any other reuse is theft and ends the whole session."""
import dataclasses
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.cookies import SimpleCookie

import pytest
import sqlalchemy as sa

from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.modules.identity import service as identity
from app.modules.identity.models import LoginSession, RefreshToken

from tests.conftest import ON_PG, reset_token, user

COOKIE = "erp_refresh"
XHR = {"X-Requested-With": "XMLHttpRequest"}
ENDED = {"detail": "Session ended; sign in again"}


def set_cookie(r):
    """The refresh cookie this response sets (a Morsel), or None."""
    jar = SimpleCookie()
    for header in r.headers.get_list("set-cookie"):
        jar.load(header)
    return jar.get(COOKIE)


def sign_in(client, email="admin@acme.com", password="supersecret1"):
    """Logs in; returns (Authorization headers, refresh token)."""
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, set_cookie(r).value


def refresh(client, token, headers=XHR):
    """POST /auth/refresh presenting exactly this refresh token (None: no cookie at all)."""
    client.cookies.clear()
    return client.post("/auth/refresh", headers={**headers, **({"Cookie": f"{COOKIE}={token}"} if token else {})})


def logout(client, token, headers=XHR):
    client.cookies.clear()
    return client.post("/auth/logout", headers={**headers, **({"Cookie": f"{COOKIE}={token}"} if token else {})})


def renewed(r):
    """(Authorization headers, refresh token) from a successful refresh."""
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, set_cookie(r).value


def me(client, h):
    return client.get("/me", headers=h)


def session_of(token) -> LoginSession:
    with SessionLocal() as db:
        row = db.scalar(sa.select(RefreshToken).where(RefreshToken.token_hash == hashlib.sha256(token.encode()).hexdigest()))
        return db.get(LoginSession, row.session_id)


def tokens_in(session_id) -> int:
    with SessionLocal() as db:
        return db.scalar(sa.select(sa.func.count()).select_from(RefreshToken).where(RefreshToken.session_id == session_id))


@pytest.fixture
def clock(monkeypatch):
    """Moves identity's clock: clock(seconds=11) puts it 11 s ahead of real time from then on. An access token made
    after that has an iat in the future, which PyJWT refuses: use access tokens made before the clock moved."""
    def move(**delta):
        monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(**delta))
    return move


def test_login_sets_an_httponly_cookie_and_the_body_never_holds_the_refresh_token(client, world):
    r = client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"})
    c = set_cookie(r)
    assert c["httponly"] and c["samesite"].lower() == "strict" and c["path"] == "/auth" and not c["secure"]  # dev
    assert int(c["max-age"]) == 12 * 3600 and len(c.value) >= 43
    assert set(r.json()) == {"access_token", "token_type", "expires_in"} and c.value not in r.text
    with SessionLocal() as db:                                   # only a hash is stored, never the token
        rows = db.execute(sa.select(RefreshToken)).scalars().all()
        assert hashlib.sha256(c.value.encode()).hexdigest() in [t.token_hash for t in rows]
        assert not any(c.value in str(v) for t in rows for v in vars(t).values())


def test_refresh_rotates_the_pair_and_role_comes_from_the_user_row(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    _, t1 = sign_in(client, "ann@acme.com")
    r = refresh(client, t1)
    h2, t2 = renewed(r)
    assert t2 != t1 and r.json()["token_type"] == "bearer" and r.json()["expires_in"] == settings.token_minutes * 60
    assert t2 not in r.text and set_cookie(r)["httponly"] and int(set_cookie(r)["max-age"]) == 12 * 3600
    assert me(client, h2).json()["role"] == "sales" and client.get("/reports/audit", headers=h2).status_code == 403
    assert session_of(t2).id == session_of(t1).id and tokens_in(session_of(t1).id) == 2
    h3, t3 = renewed(refresh(client, t2))                       # and again: the chain goes on
    assert me(client, h3).status_code == 200 and len({t1, t2, t3}) == 3


def test_a_lost_response_retried_within_the_window_gets_the_same_pair(client, world, clock):
    _, t1 = sign_in(client)
    first = refresh(client, t1)
    clock(seconds=9)                                            # the answer never arrived; the client tries again
    again = refresh(client, t1)
    assert again.status_code == 200 and again.json() == first.json()           # the same access token ...
    assert set_cookie(again).value == set_cookie(first).value                  # ... and the same refresh token
    sid = session_of(t1).id
    assert tokens_in(sid) == 2 and session_of(t1).revoked_at is None           # nothing new minted, session alive
    h2, t2 = renewed(again)
    assert me(client, h2).status_code == 200
    _, t3 = renewed(refresh(client, t2))                         # the successor works as normal
    assert t3 not in (t1, t2) and tokens_in(sid) == 3


def test_a_replay_after_the_window_ends_the_whole_session(client, world, clock):
    w = world
    h1, t1 = sign_in(client)
    h2, t2 = renewed(refresh(client, t1))
    clock(seconds=settings.refresh_reuse_grace_seconds + 1)
    r = refresh(client, t1)                                      # someone kept the old token
    assert r.status_code == 401 and r.json() == ENDED and set_cookie(r)["max-age"] == "0"
    for token in (t1, t2):                                       # the newer token stops working too ...
        assert refresh(client, token).json() == ENDED
    for h in (h1, h2):                                           # ... and so do the session's access tokens
        assert me(client, h).json() == ENDED
    s = session_of(t1)
    assert s.revoked_reason == "reuse" and s.revoked_at is not None
    assert me(client, w["h"]).status_code == 200                 # the user's other sessions go on
    audit = client.get("/reports/audit", headers=w["h"]).json()
    assert audit[0]["action"] == "refresh_token_reuse" and audit[0]["entity_id"] == me(client, w["h"]).json()["id"]


def test_a_replay_inside_the_window_after_the_successor_was_used_ends_the_session(client, world):
    _, t1 = sign_in(client)
    _, t2 = renewed(refresh(client, t1))
    h3, t3 = renewed(refresh(client, t2))                        # the successor has been used
    r = refresh(client, t1)                                      # still inside t1's window
    assert r.status_code == 401 and r.json() == ENDED
    assert refresh(client, t3).json() == ENDED and me(client, h3).json() == ENDED
    assert session_of(t1).revoked_reason == "reuse"


def test_the_successor_of_a_retry_is_used_once_like_any_token(client, world, clock):
    _, t1 = sign_in(client)
    _, t2 = renewed(refresh(client, t1))
    _, t3 = renewed(refresh(client, t2))
    clock(seconds=settings.refresh_reuse_grace_seconds + 1)
    assert refresh(client, t2).json() == ENDED                   # t2 replayed late: theft, even though t1 is older
    assert refresh(client, t3).json() == ENDED


def test_with_no_grace_any_reuse_is_theft(client, world, monkeypatch):
    monkeypatch.setattr(identity, "settings", dataclasses.replace(settings, refresh_reuse_grace_seconds=0))
    _, t1 = sign_in(client)
    _, t2 = renewed(refresh(client, t1))
    assert refresh(client, t1).json() == ENDED and refresh(client, t2).json() == ENDED


def test_a_refresh_token_expires_after_twelve_idle_hours(client, world, clock):
    _, t1 = sign_in(client)
    clock(hours=12, seconds=1)
    assert refresh(client, t1).json() == ENDED
    s = session_of(t1)
    assert s.revoked_at is None and s.revoked_reason is None     # idle, not stolen


def test_refreshing_never_outlives_the_session(client, world, monkeypatch):
    shift = timedelta(0)
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + shift)
    h, token = sign_in(client)                                   # made at real time: still a valid JWT below
    while shift < timedelta(days=7) - timedelta(hours=11):       # in use every 11 hours for a week
        shift += timedelta(hours=11)
        r = refresh(client, token)
        _, token = renewed(r)
    left = timedelta(days=7) - shift                             # the last token ends with the session, not 12 h on
    assert abs(int(set_cookie(r)["max-age"]) - left.total_seconds()) <= 2
    shift = timedelta(days=7, seconds=1)
    assert refresh(client, token).json() == ENDED and me(client, h).json() == ENDED


def test_a_deactivated_user_or_a_password_reset_ends_refresh(client, world):
    w = world
    ann_id = client.post("/users", headers=w["h"], json={"email": "ann@acme.com", "password": "supersecret1",
                                                          "role": "sales"}).json()["id"]
    _, ann_token = sign_in(client, "ann@acme.com")
    assert client.post(f"/users/{ann_id}/deactivate", headers=w["h"]).status_code == 200
    assert refresh(client, ann_token).json() == ENDED
    user(client, w, "bob@acme.com", "sales")
    _, bob_token = sign_in(client, "bob@acme.com")
    client.post("/auth/password-reset/request", json={"email": "bob@acme.com"})
    link = reset_token(client, w["h"], "bob@acme.com")
    assert client.post("/auth/password-reset/confirm", json={"token": link, "password": "brand-new-password-1"}
                       ).status_code == 200
    assert refresh(client, bob_token).json() == ENDED
    assert session_of(bob_token).revoked_reason == "password_reset"


def test_logout_ends_this_session_only_and_can_be_repeated(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    phone, phone_token = sign_in(client, "ann@acme.com")
    desk, desk_token = sign_in(client, "ann@acme.com")
    r = logout(client, phone_token)
    assert r.status_code == 204 and r.content == b"" and set_cookie(r).value == "" and set_cookie(r)["max-age"] == "0"
    assert set_cookie(r)["path"] == "/auth"
    assert refresh(client, phone_token).json() == ENDED and me(client, phone).json() == ENDED
    assert session_of(phone_token).revoked_reason == "logout"
    desk2, desk_token = renewed(refresh(client, desk_token))     # the other device is still signed in
    assert me(client, desk2).status_code == 200
    assert logout(client, phone_token).status_code == 204        # again: nothing left to end, same answer
    assert logout(client, None).status_code == 204 and logout(client, "not-a-token").status_code == 204
    assert client.post("/auth/logout-all", headers=desk2).status_code == 204
    assert refresh(client, desk_token).json() == ENDED


def test_refresh_and_logout_need_x_requested_with_so_a_cross_site_form_cannot_use_the_cookie(client, world):
    h, token = sign_in(client)
    missing = {"detail": "Missing X-Requested-With header"}
    for send in (refresh, logout):
        for headers in ({}, {"X-Requested-With": ""}):
            r = send(client, token, headers)
            assert r.status_code == 403 and r.json() == missing and set_cookie(r) is None
    assert me(client, h).status_code == 200                      # nothing was spent or ended
    assert refresh(client, token).status_code == 200


def test_refresh_without_a_usable_cookie_is_401_and_clears_it(client, world):
    for token in (None, "not-a-token", "x" * 5000):
        r = refresh(client, token)
        assert r.status_code == 401 and r.json() == ENDED
        assert set_cookie(r)["max-age"] == "0" and set_cookie(r)["path"] == "/auth"


@pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")
def test_parallel_refreshes_of_one_token_mint_one_successor(client, world, monkeypatch):
    """Two tabs (or a retry racing the original) present the same token at once: inside the window every one gets
    the same successor; with no window, one wins and the rest are theft, which ends the session."""
    _, token = sign_in(client)
    sid = session_of(token).id
    with ThreadPoolExecutor(8) as ex:
        answers = [f.result() for f in [ex.submit(refresh, client, token) for _ in range(8)]]
    assert [r.status_code for r in answers] == [200] * 8
    assert len({r.json()["access_token"] for r in answers}) == 1 and len({set_cookie(r).value for r in answers}) == 1
    assert tokens_in(sid) == 2 and session_of(token).revoked_at is None

    monkeypatch.setattr(identity, "settings", dataclasses.replace(settings, refresh_reuse_grace_seconds=0))
    _, token = sign_in(client)
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(refresh, client, token) for _ in range(8)])
    assert codes == [200] + [401] * 7 and session_of(token).revoked_reason == "reuse"
