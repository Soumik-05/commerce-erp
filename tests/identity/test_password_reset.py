"""Password reset by email (roadmap 0.2.1). The tests read the reset link from the development outbox
(GET /dev/outbox), and every outgoing connection and DNS lookup fails while they run: nothing leaves the machine."""
import asyncio
import hashlib
import json
import smtplib
import socket
import statistics
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import jwt
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.core import mail, ratelimit
from app.core.config import settings
from app.core.db import SessionLocal, utcnow
from app.main import app
from app.modules.identity import service as identity
from app.modules.identity.models import PasswordResetToken

from tests.conftest import BOTH_LIMITERS, ON_PG, TEST_REDIS_URL, login, outbox, reset_token, user

REQUEST, CONFIRM = "/auth/password-reset/request", "/auth/password-reset/confirm"
SENT = {"detail": "If that address belongs to an active account, a reset link is on its way"}
INVALID = {"detail": "This reset link is invalid or has expired"}
CHANGED = {"detail": "Password changed; sign in with the new password"}
TOO_MANY = {"detail": "Too many reset requests; try again later"}
ENDED = {"detail": "Session ended by a password change; sign in again"}
NEW_PW = "brand-new-password-1"


def _test_redis() -> tuple[str, int] | None:
    url = urllib.parse.urlsplit(TEST_REDIS_URL) if TEST_REDIS_URL else None
    return (url.hostname, url.port or 6379) if url else None


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any outgoing connection or DNS lookup fails the test, except to the Redis of the limit tests run on the Redis
    limiter (TEST_REDIS_URL). (The database driver, libpq, does not use Python's sockets, and neither does the test
    client.)"""
    redis_at = _test_redis()

    def refuse_but_redis(real):
        def call(*args, **kwargs):
            host, port = args[0] if isinstance(args[0], tuple) else args[:2]
            if redis_at and (host, int(port or 0)) == redis_at:
                return real(*args, **kwargs)
            raise AssertionError(f"network call during a test: {args[:2]}")
        return call
    monkeypatch.setattr(socket, "create_connection", refuse_but_redis(socket.create_connection))
    monkeypatch.setattr(socket, "getaddrinfo", refuse_but_redis(socket.getaddrinfo))
    monkeypatch.setattr(smtplib.SMTP, "connect", lambda *a, **k: refuse_but_redis(None)(("smtp", 25)))


def ask(client, email):
    return client.post(REQUEST, json={"email": email})


def confirm(client, token, password=NEW_PW):
    return client.post(CONFIRM, json={"token": token, "password": password})


def from_ip(ip):
    return TestClient(app, client=(ip, 50000))


def claims(headers):
    return jwt.decode(headers["Authorization"].split()[1], settings.secret_key, algorithms=[settings.algorithm])


def test_the_link_from_the_email_works_once_and_replaces_the_password(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    assert mail.sender().enabled and type(mail.sender()) is mail.OutboxSender
    r = ask(client, "Ann@Acme.com")                       # any case, like login
    assert r.status_code == 202 and r.json() == SENT
    [email] = outbox(client, w["h"], "ann@acme.com")
    assert email["subject"] == "Reset your password"
    assert "Acme Mfg" in email["body"] and "30 minutes" in email["body"]
    assert "http://localhost:8000/app/#/reset-password?token=" in email["body"]
    token = reset_token(client, w["h"], "ann@acme.com")
    assert confirm(client, token).json() == CHANGED
    r = confirm(client, token, "another-password-2")      # single use
    assert r.status_code == 400 and r.json() == INVALID
    assert client.post("/auth/login", data={"username": "ann@acme.com", "password": "supersecret1"}).status_code == 401
    login(client, "ann@acme.com", NEW_PW)


def test_existing_sessions_end_at_a_reset_and_a_new_login_works(client, world):
    w = world
    ann = user(client, w, "ann@acme.com", "sales")
    assert client.get("/me", headers=ann).status_code == 200
    ask(client, "ann@acme.com")
    assert confirm(client, reset_token(client, w["h"], "ann@acme.com")).status_code == 200
    for path in ("/me", "/items"):                         # the session from before the reset is over at once
        r = client.get(path, headers=ann)
        assert r.status_code == 401 and r.json() == ENDED
    assert client.get("/me", headers=w["h"]).status_code == 200   # other users keep their sessions
    fresh = login(client, "ann@acme.com", NEW_PW)
    assert client.get("/me", headers=fresh).json()["email"] == "ann@acme.com"
    # a token without an issue time (made before this change) cannot prove it is newer than the reset ...
    old_style = {k: v for k, v in claims(fresh).items() if k != "iat"}
    tok = jwt.encode(old_style, settings.secret_key, algorithm=settings.algorithm)
    assert client.get("/me", headers={"Authorization": f"Bearer {tok}"}).json() == ENDED
    # ... but keeps working for a user who never reset a password
    old_style = {k: v for k, v in claims(w["h"]).items() if k != "iat"}
    tok = jwt.encode(old_style, settings.secret_key, algorithm=settings.algorithm)
    assert client.get("/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_an_expired_link_fails(client, world, monkeypatch):
    w = world
    user(client, w, "ann@acme.com", "sales")
    ask(client, "ann@acme.com")
    token = reset_token(client, w["h"], "ann@acme.com")
    monkeypatch.setattr(identity, "utcnow", lambda: utcnow() + timedelta(minutes=30, seconds=1))
    r = confirm(client, token)
    assert r.status_code == 400 and r.json() == INVALID
    login(client, "ann@acme.com")                         # the password did not change
    monkeypatch.setattr(identity, "utcnow", utcnow)
    assert confirm(client, token).status_code == 200      # only the clock made it fail


def test_the_database_holds_only_a_hash_of_the_token(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    ask(client, "ann@acme.com")
    token = reset_token(client, w["h"], "ann@acme.com")
    with SessionLocal() as db:
        [row] = db.scalars(sa.select(PasswordResetToken)).all()
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert row.expires_at - row.created_at == timedelta(minutes=30) and row.used_at is None
        values = [str(v) for v in db.execute(sa.select(PasswordResetToken.__table__)).one()]
        audit = [str(v) for v in db.execute(sa.text("SELECT detail FROM audit_log")).scalars()]
    assert len(token) >= 43 and not any(token in v for v in values + audit)
    confirm(client, token)
    with SessionLocal() as db:
        assert db.scalars(sa.select(PasswordResetToken)).one().used_at is not None


def test_unknown_and_deactivated_addresses_get_the_same_answer_and_no_email(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    bob_id = client.post("/users", headers=w["h"], json={"email": "bob@acme.com", "password": "supersecret1",
                                                          "role": "sales"}).json()["id"]
    assert client.post(f"/users/{bob_id}/deactivate", headers=w["h"]).status_code == 200
    answers = []
    for email in ("ann@acme.com", "ghost@nowhere.com", "bob@acme.com"):
        r = ask(client, email)
        answers.append((r.status_code, r.content, sorted((k, v) for k, v in r.headers.items() if k != "x-request-id")))
    assert answers[0] == answers[1] == answers[2] and answers[0][0] == 202
    assert [e["to"] for e in outbox(client, w["h"])] == ["ann@acme.com"]
    with SessionLocal() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(PasswordResetToken)) == 1


def test_a_link_sent_before_the_user_was_deactivated_fails(client, world):
    w = world
    ann_id = client.post("/users", headers=w["h"], json={"email": "ann@acme.com", "password": "supersecret1",
                                                          "role": "sales"}).json()["id"]
    ask(client, "ann@acme.com")
    token = reset_token(client, w["h"], "ann@acme.com")
    assert client.post(f"/users/{ann_id}/deactivate", headers=w["h"]).status_code == 200
    r = confirm(client, token)
    assert r.status_code == 400 and r.json() == INVALID


# ---- the answer cannot depend on the address: it is sent before any lookup, and the email after it
def post_like_a_server(path, payload):
    """Calls the app the way a server does. Returns (status, body, seconds until the last byte of the response was
    sent, seconds until the app returned). Background work runs between the two."""
    body = json.dumps(payload).encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                         (b"content-length", str(len(body)).encode())],
             "client": ("198.51.100.1", 50000), "server": ("testserver", 80)}
    got = {"body": b""}

    async def run():
        delivered = False

        async def receive():
            nonlocal delivered
            if delivered:                 # the client stays connected until the app is done
                await asyncio.sleep(3600)
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                got["status"] = message["status"]
            elif message["type"] == "http.response.body":
                got["body"] += message.get("body", b"")
                if not message.get("more_body"):
                    got["sent"] = time.perf_counter()

        start = time.perf_counter()
        await app(scope, receive, send)
        got["sent"], got["done"] = got["sent"] - start, time.perf_counter() - start

    asyncio.run(run())
    return got["status"], json.loads(got["body"]), got["sent"], got["done"]


class SlowOutbox(mail.OutboxSender):
    def send(self, msg):
        time.sleep(0.6)                   # a slow mail server
        super().send(msg)


@pytest.mark.alone   # a timing test: other tests running at the same time would skew it
def test_the_answer_is_sent_before_the_email_and_takes_as_long_for_any_address(client, world, monkeypatch):
    w = world
    user(client, w, "ann@acme.com", "sales")
    monkeypatch.setattr(mail, "_sender", SlowOutbox())
    status, body, sent, done = post_like_a_server(REQUEST, {"email": "ann@acme.com"})
    assert (status, body) == (202, SENT)
    assert sent < 0.3 <= 0.6 <= done, (sent, done)        # the slow send came after the answer
    assert [e["to"] for e in outbox(client, w["h"])] == ["ann@acme.com"]
    monkeypatch.setattr(mail, "_sender", mail.OutboxSender())
    known, unknown = [], []
    for _ in range(9):                                     # interleaved, medians: robust to a busy machine
        for email, times in (("ann@acme.com", known), ("ghost@nowhere.com", unknown)):
            ratelimit.current().reset()                   # the timing, not the limits
            status, body, sent, _ = post_like_a_server(REQUEST, {"email": email})
            assert (status, body) == (202, SENT)
            times.append(sent)
    ratio = statistics.median(known) / statistics.median(unknown)
    assert 0.5 < ratio < 2.0, (ratio, known, unknown)


# ---- rate limits: the same for any address, so they reveal nothing either
@BOTH_LIMITERS
def test_requests_are_limited_per_address_and_per_ip_whether_or_not_the_address_exists(client, world, limiter_backend):
    w = world
    user(client, w, "ann@acme.com", "sales")
    for email in ("ann@acme.com", "ghost@nowhere.com"):
        codes = [ask(client, email).status_code for _ in range(6)]
        assert codes == [202] * 5 + [429], (email, codes)
        assert ask(from_ip("203.0.113.50"), email).json() == TOO_MANY   # per address, from every IP
    assert len(outbox(client, w["h"], "ann@acme.com")) == 5
    sweeper = from_ip("203.0.113.9")
    codes = [ask(sweeper, f"person{i}@nowhere.com").status_code for i in range(21)]
    assert codes == [202] * 20 + [429]
    r = ask(sweeper, "someone-else@nowhere.com")
    assert r.status_code == 429 and r.json() == TOO_MANY
    assert ask(from_ip("203.0.113.10"), "someone-else@nowhere.com").status_code == 202


@BOTH_LIMITERS
def test_failed_confirms_are_limited_per_ip(client, world, limiter_backend):
    w = world
    user(client, w, "ann@acme.com", "sales")
    ask(client, "ann@acme.com")
    token = reset_token(client, w["h"], "ann@acme.com")
    guesser = from_ip("203.0.113.66")
    assert [confirm(guesser, f"guess-{i}").status_code for i in range(20)] == [400] * 20
    r = confirm(guesser, token)
    assert r.status_code == 429 and r.json() == TOO_MANY
    assert confirm(client, token).status_code == 200      # from another IP the link still works


@BOTH_LIMITERS
def test_a_reset_lifts_the_login_lockout_from_that_ip(client, world, limiter_backend):
    w = world
    user(client, w, "ann@acme.com", "sales")
    codes = [client.post("/auth/login", data={"username": "ann@acme.com", "password": "forgot-it-1"}).status_code
             for _ in range(6)]
    assert codes == [401] * 5 + [429]
    ask(client, "ann@acme.com")
    assert confirm(client, reset_token(client, w["h"], "ann@acme.com")).status_code == 200
    login(client, "ann@acme.com", NEW_PW)


def test_the_request_and_the_reset_are_audited(client, world):
    w = world
    ann = user(client, w, "ann@acme.com", "sales")
    ann_id = client.get("/me", headers=ann).json()["id"]
    ask(client, "ann@acme.com")
    confirm(client, reset_token(client, w["h"], "ann@acme.com"))
    rows = [a for a in client.get("/reports/audit", headers=w["h"]).json() if a["entity"] == "user"]
    assert [(a["action"], a["entity_id"], a["user_id"], a["detail"]) for a in rows[:2]] == [
        ("password_reset", ann_id, ann_id, {"ip": "testclient"}),
        ("password_reset_request", ann_id, ann_id, {"ip": "testclient"})]


def test_requests_answer_503_when_email_is_disabled(client, world, monkeypatch):
    w = world
    user(client, w, "ann@acme.com", "sales")
    monkeypatch.setattr(mail, "_sender", mail.DisabledSender())
    for email in ("ann@acme.com", "ghost@nowhere.com"):
        r = ask(client, email)
        assert r.status_code == 503 and r.json() == {
            "detail": "Password reset by email is not configured; ask an administrator"}
    assert outbox(client, w["h"]) == []


def test_bad_input_is_a_422(client):
    assert client.post(REQUEST, json={"email": "not-an-email"}).status_code == 422
    assert client.post(REQUEST, json={}).status_code == 422
    assert client.post(CONFIRM, json={"token": "t" * 201, "password": NEW_PW}).status_code == 422
    assert client.post(CONFIRM, json={"token": "abc", "password": "short"}).status_code == 422
    assert client.post(CONFIRM, json={"token": "abc", "password": "x" * 73}).status_code == 422


@pytest.mark.skipif(not ON_PG, reason="needs PostgreSQL (TEST_DATABASE_URL)")
def test_parallel_confirms_change_the_password_once(client, world):
    w = world
    user(client, w, "ann@acme.com", "sales")
    ask(client, "ann@acme.com")
    token = reset_token(client, w["h"], "ann@acme.com")
    with ThreadPoolExecutor(8) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(confirm, client, token) for _ in range(8)])
    assert codes == [200] + [400] * 7
    # two different links of one user, at once: one wins and spends the other (no deadlock, no 409)
    ask(client, "ann@acme.com")
    ask(client, "ann@acme.com")
    first, second = [reset_token(client, w["h"], "ann@acme.com", n) for n in (0, 1)]
    with ThreadPoolExecutor(2) as ex:
        codes = sorted(f.result().status_code for f in [ex.submit(confirm, client, t, "third-password-3")
                                                         for t in (first, second)])
    assert codes == [200, 400]
    login(client, "ann@acme.com", "third-password-3")
