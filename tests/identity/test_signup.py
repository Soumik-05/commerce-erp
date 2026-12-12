"""Company signup."""
import dataclasses


# ---- findings 9, 10, 16: brute force, enumeration, signup abuse
def test_signup_is_rate_limited_and_can_be_disabled(client, monkeypatch):
    codes = [client.post("/auth/register-tenant", json={"company": f"Co{i}", "email": f"u{i}@x.com", "password": "supersecret1"}).status_code for i in range(7)]
    assert codes[:5] == [201] * 5 and codes[5:] == [429, 429]
    from app.core.ratelimit import limiter
    from app.modules.identity import router as auth
    limiter.reset()
    monkeypatch.setattr(auth, "settings", dataclasses.replace(auth.settings, allow_signup=False))
    assert client.post("/auth/register-tenant", json={"company": "Zed", "email": "z@x.com", "password": "supersecret1"}).status_code == 403


# ---- findings 6, 7: password length, email case
def test_long_password_rejected_cleanly_and_emails_are_case_insensitive(client, world):
    r = client.post("/auth/register-tenant", json={"company": "Long", "email": "l@l.com", "password": "x" * 100})
    assert r.status_code == 422
    r = client.post("/auth/register-tenant", json={"company": "Dup", "email": "ADMIN@Acme.com", "password": "supersecret1"})
    assert r.status_code == 409
    assert client.post("/auth/login", data={"username": "ADMIN@ACME.COM", "password": "supersecret1"}).status_code == 200
