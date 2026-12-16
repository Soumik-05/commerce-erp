"""Company signup."""
import dataclasses
import os
import subprocess
import sys
import uuid

from tests.conftest import BOTH_LIMITERS, ROOT

SIGNUP_CALL = ("from fastapi.testclient import TestClient\nfrom app.main import app\nwith TestClient(app) as c:\n"
               "    r = c.post('/auth/register-tenant', json={'company': 'Co', 'email': 'a@b.com', 'password': 'supersecret1', 'gstin': '27AAPFU0939F1ZV'})\n"
               "    print(r.status_code, r.json())")


def signup_in_fresh_process(tmp_path, env_name, **env):
    """One signup in a new process, so Settings is read from exactly this environment, on a new database of its own:
    a database built by an earlier call may come from older code (R23: changing a model between two calls that shared
    one made the second answer 500)."""
    e = {k: v for k, v in os.environ.items() if k not in ("ALLOW_SIGNUP", "ENV", "DATABASE_URL", "TEST_DATABASE_URL")}
    db = f"sqlite:///{tmp_path.as_posix()}/{env_name}-{uuid.uuid4().hex}.db"
    e.update(ENV=env_name, DATABASE_URL=db, SECRET_KEY="s" * 40,
             EMAIL_BACKEND="disabled" if env_name == "production" else "outbox", **env)  # production needs one
    if env_name == "production":
        e["RATE_LIMIT_BACKEND"] = "memory"   # and one of these
    r = subprocess.run([sys.executable, "-c", SIGNUP_CALL], cwd=ROOT, env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-1500:]
    answer = r.stdout.strip().splitlines()[-1]
    # Every answer the tests expect is a 403 or a 201. Anything else shows the app's own log, which holds the traceback
    # of a 500 (R23: one 500 here was seen once and could not be reproduced).
    assert answer.startswith(("403 ", "201 ")), f"{answer}\n--- the app's log:\n{r.stderr[-6000:]}"
    return answer


# ---- R4: signup is off unless ALLOW_SIGNUP=true
def test_signup_is_off_unless_allow_signup_is_set(tmp_path):
    off = "403 {'detail': 'Signup is disabled; ask an administrator'}"
    assert signup_in_fresh_process(tmp_path, "production") == off
    assert signup_in_fresh_process(tmp_path, "dev") == off
    assert signup_in_fresh_process(tmp_path, "production", ALLOW_SIGNUP="false") == off
    assert signup_in_fresh_process(tmp_path, "dev", ALLOW_SIGNUP="true").startswith("201 ")


# ---- findings 9, 10, 16: brute force, enumeration, signup abuse
@BOTH_LIMITERS
def test_signup_is_rate_limited_and_can_be_disabled(client, monkeypatch, limiter_backend):
    codes = [client.post("/auth/register-tenant", json={"company": f"Co{i}", "email": f"u{i}@x.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"}).status_code for i in range(7)]
    assert codes[:5] == [201] * 5 and codes[5:] == [429, 429]
    from app.core import ratelimit
    from app.modules.identity import router as auth
    ratelimit.current().reset()
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, allow_signup=False))
    assert client.post("/auth/register-tenant", json={"company": "Zed", "email": "z@x.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"}).status_code == 403


# ---- findings 6, 7: password length, email case
def test_long_password_rejected_cleanly_and_emails_are_case_insensitive(client, world):
    r = client.post("/auth/register-tenant", json={"company": "Long", "email": "l@l.com", "password": "x" * 100, "gstin": "27AAPFU0939F1ZV"})
    assert r.status_code == 422
    r = client.post("/auth/register-tenant", json={"company": "Dup", "email": "ADMIN@Acme.com", "password": "supersecret1", "gstin": "27AAPFU0939F1ZV"})
    assert r.status_code == 409
    assert client.post("/auth/login", data={"username": "ADMIN@ACME.COM", "password": "supersecret1"}).status_code == 200
