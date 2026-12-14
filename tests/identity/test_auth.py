"""Login and tokens."""
import dataclasses
import statistics
import time

import jwt
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings

from tests.conftest import BOTH_LIMITERS, user


def test_auth_rejects_bad_credentials_and_tokens(client, world):
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "wrong-password"}).status_code == 401
    assert client.get("/items", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get("/items").status_code == 401


def test_token_without_required_claims_is_401_not_500(client, world):
    for claims in ({"tid": 1}, {"sub": "1"}, {"sub": "abc", "tid": 1}):
        tok = jwt.encode(claims, settings.secret_key, algorithm=settings.algorithm)
        r = client.get("/items", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401, (claims, r.status_code)


# ---- finding 8: guessable secret
def test_forged_token_with_old_default_secret_is_rejected(client, world):
    # The attacker's key is the old 23-byte default: PyJWT warns that it is too short, which is the point here.
    with pytest.warns(jwt.warnings.InsecureKeyLengthWarning):
        forged = jwt.encode({"sub": "1", "tid": 1, "role": "admin", "exp": int(time.time()) + 600},
                            "change-me-in-production", algorithm="HS256")
    assert client.get("/reports/audit", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# ---- findings 9, 10, 16: brute force, enumeration, signup abuse
@BOTH_LIMITERS
def test_login_lockout_after_repeated_failures(client, world, limiter_backend):
    for _ in range(5):
        assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 401
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 429
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"}).status_code == 429


# ---- R5: a stranger cannot lock the owner out
def from_ip(ip):
    from app.main import app
    return TestClient(app, client=(ip, 50000))


def login_code(c, password):
    return c.post("/auth/login", data={"username": "admin@acme.com", "password": password}).status_code


@BOTH_LIMITERS
def test_failures_from_one_ip_do_not_lock_out_the_owner_on_another(client, world, limiter_backend):
    stranger, owner = from_ip("203.0.113.7"), from_ip("198.51.100.20")
    assert [login_code(stranger, "nope-nope-1") for _ in range(6)] == [401] * 5 + [429]
    assert login_code(stranger, "supersecret1") == 429        # locked: this address from that IP
    assert login_code(owner, "supersecret1") == 200            # the owner, elsewhere, is not


@BOTH_LIMITERS
def test_a_higher_per_email_ceiling_still_caps_guessing_from_many_ips(client, world, monkeypatch, limiter_backend):
    from app.modules.identity import router as auth
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, rate_login_email_ip=2, rate_login_email=5))
    owner = from_ip("198.51.100.20")
    for ip in ("203.0.113.1", "203.0.113.2"):
        assert [login_code(from_ip(ip), "nope-nope-1") for _ in range(3)] == [401, 401, 429]
    assert login_code(owner, "supersecret1") == 200            # 4 failures across IPs: under the ceiling
    assert login_code(from_ip("203.0.113.3"), "nope-nope-1") == 401
    r = owner.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"})
    assert r.status_code == 429 and r.json() == {"detail": "Too many failed attempts; try again later"}


@pytest.mark.alone   # a timing test: other tests running at the same time would skew it
def test_unknown_and_known_emails_take_similar_time(client, world):
    from app.core import ratelimit

    def took(email):
        ratelimit.current().reset()                       # the timing, not the limits
        start = time.perf_counter()
        r = client.post("/auth/login", data={"username": email, "password": "wrongwrong1"})
        assert r.status_code == 401
        return time.perf_counter() - start
    known, unknown = [], []
    for _ in range(9):                                     # interleaved, medians: robust to a busy machine (R16 a)
        known.append(took("admin@acme.com"))
        unknown.append(took("ghost@nowhere.com"))
    ratio = statistics.median(known) / statistics.median(unknown)
    assert 0.5 < ratio < 2.0, (ratio, known, unknown)


def test_every_login_attempt_runs_exactly_one_password_check(client, world, monkeypatch):
    """Why an unknown address takes as long as a known one, without a clock: exactly one bcrypt check per attempt,
    whether the address is unknown, the password wrong, the user deactivated or the login right (R16 a)."""
    import bcrypt
    from app.core import ratelimit
    w = world
    r = client.post("/users", headers=w["h"], json={"email": "gone@acme.com", "password": "supersecret1", "role": "sales"})
    assert r.status_code == 201
    assert client.post(f"/users/{r.json()['id']}/deactivate", headers=w["h"]).status_code == 200
    checks, real = [], bcrypt.checkpw
    monkeypatch.setattr(bcrypt, "checkpw", lambda pw, hashed: checks.append(hashed) or real(pw, hashed))
    for email, password, status in (("ghost@nowhere.com", "wrongwrong1", 401), ("admin@acme.com", "wrongwrong1", 401),
                                    ("gone@acme.com", "supersecret1", 401), ("admin@acme.com", "supersecret1", 200)):
        ratelimit.current().reset()
        checks.clear()
        got = client.post("/auth/login", data={"username": email, "password": password}).status_code
        assert (got, len(checks)) == (status, 1), email
