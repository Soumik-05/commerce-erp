"""Rate limits of the real app under uvicorn, with requests that arrive at the same moment (R22): before, every
request of a burst passed the check before any was counted, so a burst got as many guesses as the server ran at
once instead of the limit (the password burst showed it; the code check is fast enough that its burst rarely
overlapped, so that test guards it). With RATE_LIMIT_BACKEND=redis, two instances sharing one Redis enforce one
combined limit, and an instance whose Redis is down refuses sign-in with 503 (roadmap 0.2.4)."""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from contextlib import ExitStack

from app.modules.identity import mfa

from tests.conftest import TEST_REDIS_URL, free_port, needs_redis, redis_prefix, running_api, signup


def post(url, form=None, body=None):
    if form is not None:
        data, kind = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    else:
        data, kind = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(url, data, {"Content-Type": kind}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def burst(n, send):
    """n requests released together; their statuses, sorted."""
    start = threading.Barrier(n)

    def one(i):
        start.wait()
        return send(i)[0]
    with ThreadPoolExecutor(n) as pool:
        return sorted(pool.map(one, range(n)))


def wrong_code(secret):
    """A 6-digit code that is none of the codes the app accepts now."""
    now = time.time()
    valid = {mfa.totp(secret, now + d) for d in (-60, -30, 0, 30, 60)}
    return next(c for c in ("000000", "000001", "000002", "000003", "000004", "000005") if c not in valid)


def test_a_burst_of_wrong_passwords_gets_exactly_the_lockout_limit(client, tmp_path):
    signup(client)
    with running_api(dict(os.environ), tmp_path / "api.log") as base:
        statuses = burst(20, lambda i: post(base + "/auth/login",
                                            form={"username": "admin@acme.com", "password": f"wrong-{i}-password"}))
        assert statuses == [401] * 5 + [429] * 15, statuses
        assert post(base + "/auth/login", form={"username": "admin@acme.com", "password": "supersecret1"})[0] == 429


def test_a_burst_of_wrong_codes_gets_exactly_the_code_limit(client, tmp_path):
    signup(client)                                             # the admin has two-factor on
    with running_api(dict(os.environ), tmp_path / "api.log") as base:
        status, answer = post(base + "/auth/login", form={"username": "admin@acme.com", "password": "supersecret1"})
        assert status == 200 and answer["mfa"] == "code", answer
        ticket, code = answer["mfa_token"], wrong_code(client.mfa_secrets["admin@acme.com"])
        statuses = burst(20, lambda i: post(base + "/auth/login/code", body={"mfa_token": ticket, "code": code}))
        assert statuses == [401] * 5 + [429] * 15, statuses


def with_redis(url, prefix):
    return {**os.environ, "RATE_LIMIT_BACKEND": "redis", "REDIS_URL": url, "RATE_LIMIT_PREFIX": prefix}


@needs_redis
def test_two_instances_sharing_one_redis_enforce_one_combined_limit(client, tmp_path):
    signup(client)
    env = with_redis(TEST_REDIS_URL, redis_prefix())
    with ExitStack() as both:
        a, b = (both.enter_context(running_api(env, tmp_path / f"api-{n}.log")) for n in "ab")
        wrong = lambda base, i: post(base + "/auth/login", form={"username": "admin@acme.com", "password": f"no-{i}-pw"})
        assert [wrong(base, i)[0] for i, base in enumerate([a, b, a, b, a, b, a])] == [401] * 5 + [429] * 2
        assert post(b + "/auth/login", form={"username": "admin@acme.com", "password": "supersecret1"})[0] == 429
        # a burst over both instances at once: still one limit (other address, same IP: 5 of its 15 left)
        signup(client, company="Beta", email="ben@beta.com")
        statuses = burst(20, lambda i: post((a, b)[i % 2] + "/auth/login",
                                            form={"username": "ben@beta.com", "password": f"wrong-{i}-password"}))
        assert statuses == [401] * 5 + [429] * 15, statuses


def test_an_instance_whose_redis_is_down_starts_and_refuses_sign_in_with_503(client, tmp_path):
    signup(client)
    log = tmp_path / "api.log"
    env = with_redis(f"redis://:not-the-password@127.0.0.1:{free_port()}/0", redis_prefix())
    with running_api(env, log) as base:
        with urllib.request.urlopen(base + "/health", timeout=10) as r:
            assert r.status == 200
        assert post(base + "/auth/login", form={"username": "admin@acme.com", "password": "supersecret1"}) == (
            503, {"detail": "Temporarily unavailable; try again shortly"})
    text = log.read_text()
    assert "Redis is not reachable" in text and "not-the-password" not in text
