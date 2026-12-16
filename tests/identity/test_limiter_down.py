"""With the shared limiter (Redis) unreachable, every endpoint that limits guesses answers 503 instead of letting the
guesses through unlimited, and the rest of the API keeps working (roadmap 0.2.4)."""
import pytest

from app.core import ratelimit
from app.core.ratelimit import RedisWindow

from tests.conftest import free_port, redis_prefix, user

DOWN = {"detail": "Temporarily unavailable; try again shortly"}
XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def redis_down():
    def down():
        ratelimit.use(RedisWindow(f"redis://:not-the-password@127.0.0.1:{free_port()}/0", redis_prefix(),
                                  "test-secret-key-that-is-long-enough-32+chars"))
    before = ratelimit.current()
    yield down
    ratelimit.use(before)


def test_limited_endpoints_answer_503_and_the_rest_keep_working(client, world, redis_down):
    h = world["h"]                                                            # signed in before Redis went down
    p = user(client, world, "p@acme.com", "purchaser")
    ticket = client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"}).json()
    assert ticket["mfa"] == "code"
    redis_down()
    calls = {
        "login": client.post("/auth/login", data={"username": "admin@acme.com", "password": "supersecret1"}),
        "login code": client.post("/auth/login/code", json={"mfa_token": ticket["mfa_token"], "code": "123456"}),
        "signup": client.post("/auth/register-tenant", json={"company": "New", "email": "n@new.com",
                                                             "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"}),
        "reset request": client.post("/auth/password-reset/request", json={"email": "admin@acme.com"}),
        "reset confirm": client.post("/auth/password-reset/confirm", json={"token": "x" * 43,
                                                                           "password": "a-new-password-1"}),
        "two-factor setup confirm": client.post("/auth/mfa/confirm", headers=p, json={"code": "123456"}),
    }
    assert {name: (r.status_code, r.json()) for name, r in calls.items()} == {name: (503, DOWN) for name in calls}
    assert client.get("/me", headers=h).status_code == 200                   # signed-in work goes on
    assert client.get("/items", headers=h).status_code == 200
    assert client.post("/auth/refresh", headers=XHR).status_code == 200      # and sessions are renewed
