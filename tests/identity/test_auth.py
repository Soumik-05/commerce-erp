"""Login and tokens."""
import time

import jwt

from app.core.config import settings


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
    import jwt
    forged = jwt.encode({"sub": "1", "tid": 1, "role": "admin", "exp": int(time.time()) + 600},
                        "change-me-in-production", algorithm="HS256")
    assert client.get("/reports/audit", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


# ---- findings 9, 10, 16: brute force, enumeration, signup abuse
def test_login_lockout_after_repeated_failures(client, world):
    for _ in range(5):
        assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 401
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "nope-nope-1"}).status_code == 429
    assert client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"}).status_code == 429


def test_unknown_and_known_emails_take_similar_time(client, world):
    def t(email):
        s = time.perf_counter()
        client.post("/auth/login", data={"username": email, "password": "wrongwrong1"})
        return time.perf_counter() - s
    known, unknown = t("admin@acme.com"), t("ghost@nowhere.com")
    assert 0.3 < known / unknown < 3.0
