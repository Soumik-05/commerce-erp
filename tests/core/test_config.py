"""Configuration refuses unsafe settings."""
import glob
import re

import pytest

from tests.conftest import ROOT, run_py


# ---- finding 8: guessable secret
@pytest.mark.parametrize("env", [{}, {"SECRET_KEY": "change-me-in-production"}, {"SECRET_KEY": "short"}])
def test_app_refuses_weak_secret(env):
    r = run_py("import app.core.config", **env)
    assert r.returncode != 0 and "SECRET_KEY" in r.stderr


# ---- 0.2.2: short access tokens, renewed with the refresh cookie
def test_session_lifetimes_default_to_short_access_tokens():
    names = ("TOKEN_MINUTES", "SESSION_MAX_DAYS", "REFRESH_IDLE_HOURS", "REFRESH_REUSE_GRACE_SECONDS")
    code = ("from app.core.config import settings as s; "
            "print(s.token_minutes, s.session_max_days, s.refresh_idle_hours, s.refresh_reuse_grace_seconds)")
    r = run_py(code, SECRET_KEY="k" * 32, **{n: "" for n in names})   # unset: an empty value counts as unset
    assert r.returncode == 0 and r.stdout.split() == ["15", "7", "12", "10"], r.stderr


# ---- 0.2.2: a lifetime below 1 would end every session as it starts
@pytest.mark.parametrize("name", ["TOKEN_MINUTES", "SESSION_MAX_DAYS", "REFRESH_IDLE_HOURS"])
@pytest.mark.parametrize("value", ["0", "-5"])
def test_app_refuses_lifetimes_below_one(name, value):
    r = run_py("import app.core.config", SECRET_KEY="k" * 32, **{name: value})
    assert r.returncode != 0 and f"{name} must be at least 1, not {value}" in r.stderr
    assert run_py("import app.core.config", SECRET_KEY="k" * 32, **{name: "1"}).returncode == 0


def test_app_refuses_a_reuse_window_over_a_minute_or_below_zero():
    for value in ("-1", "61"):
        r = run_py("import app.core.config", SECRET_KEY="k" * 32, REFRESH_REUSE_GRACE_SECONDS=value)
        assert r.returncode != 0 and f"REFRESH_REUSE_GRACE_SECONDS must be between 0 and 60, not {value}" in r.stderr
    for value in ("0", "60"):
        assert run_py("import app.core.config", SECRET_KEY="k" * 32, REFRESH_REUSE_GRACE_SECONDS=value).returncode == 0


# ---- 0.2.3: the key that encrypts two-factor secrets, and the old ones that still decrypt after a rotation
@pytest.mark.parametrize("value", ["", "abc", "g" * 64, "a1" * 31, "a1" * 33])
def test_app_refuses_a_missing_or_malformed_mfa_key(value):
    r = run_py("import app.core.config", SECRET_KEY="k" * 32, MFA_ENCRYPTION_KEY=value)
    assert r.returncode != 0 and "MFA_ENCRYPTION_KEY must be 64 hex characters (try: openssl rand -hex 32)" in r.stderr


def test_app_refuses_the_secret_key_as_mfa_key_and_bad_old_keys():
    r = run_py("import app.core.config", SECRET_KEY="a1" * 32, MFA_ENCRYPTION_KEY="A1" * 32)
    assert r.returncode != 0 and "MFA_ENCRYPTION_KEY must not be the same as SECRET_KEY" in r.stderr
    key = dict(SECRET_KEY="k" * 32, MFA_ENCRYPTION_KEY="b2" * 32)
    r = run_py("import app.core.config", **key, MFA_ENCRYPTION_KEYS_OLD="c3" * 32 + ",nope")
    assert r.returncode != 0 and "MFA_ENCRYPTION_KEYS_OLD must be keys of 64 hex characters, separated by commas" in r.stderr
    r = run_py("import app.core.config", **key, MFA_ENCRYPTION_KEYS_OLD="c3" * 32 + "," + "B2" * 32)
    assert r.returncode != 0 and "MFA_ENCRYPTION_KEYS_OLD must not list the current MFA_ENCRYPTION_KEY" in r.stderr
    code = "from app.core.config import settings as s; print(len(s.mfa_encryption_keys_old), 'b2' in repr(s))"
    r = run_py(code, **key, MFA_ENCRYPTION_KEYS_OLD=f" {'c3' * 32} , {'d4' * 32},")
    assert r.returncode == 0 and r.stdout.split() == ["2", "False"], r.stderr   # keys never in a repr (logs)


PREFLIGHT = """
from fastapi.testclient import TestClient
from app.main import app
for origin in ("https://ui.example.com", "https://evil.example"):
    r = TestClient(app).options("/auth/refresh", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                          "Access-Control-Request-Headers": "x-requested-with"})
    print(r.status_code, r.headers.get("access-control-allow-origin"), r.headers.get("access-control-allow-credentials"),
          "x-requested-with" in r.headers.get("access-control-allow-headers", "").lower())
"""


def test_cors_sends_credentials_only_to_listed_origins_and_never_to_every_site():
    env = dict(SECRET_KEY="k" * 32, ENV="dev", DATABASE_URL="sqlite://", EMAIL_BACKEND="outbox")
    for origins in ("*", "https://ui.example.com,*"):
        r = run_py("import app.core.config", **env, CORS_ORIGINS=origins)
        assert r.returncode != 0 and "CORS_ORIGINS must list the UI's origins, not *" in r.stderr
    r = run_py(PREFLIGHT, **env, CORS_ORIGINS="https://ui.example.com")
    assert r.returncode == 0, r.stderr
    listed, other = r.stdout.split("\n")[:2]
    assert listed == "200 https://ui.example.com true True"
    assert other.startswith("400 None ")    # no Access-Control-Allow-Origin: the browser keeps the answer from the page


# ---- 0.2.1: secrets live in .env files, which never reach an image
def docker_excludes(path: str, patterns: list[str]) -> bool:
    """Whether Docker leaves path (relative to the build context, with /) out of the context: the last pattern that
    matches the path or one of its parent folders wins, and a pattern starting with ! includes it again. Unlike
    .gitignore, a pattern without ** matches from the context root only (`.env` is the root .env file alone)."""
    parts, excluded = path.split("/"), False
    for raw in patterns:
        negate = raw.startswith("!")
        regex = glob.translate(raw.lstrip("!").strip().strip("/"), recursive=True, include_hidden=True)
        if any(re.fullmatch(regex, "/".join(parts[:n])) for n in range(1, len(parts) + 1)):
            excluded = not negate
    return excluded


def test_dockerignore_keeps_env_files_in_every_folder_out_of_the_image():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    patterns = [p.strip() for p in lines if p.strip() and not p.lstrip().startswith("#")]
    for path in (".env", "app/.env", "scripts/.env", "frontend/.env", "app/modules/identity/.env", "db/x/y/.env"):
        assert docker_excludes(path, patterns), f"{path} would be copied into the image"
    for path in ("app/main.py", "scripts/smoke_e2e.py", "requirements.txt", "app/core/config.py"):
        assert not docker_excludes(path, patterns), f"{path} would be missing from the image"
    # the checker itself follows Docker's rules
    assert docker_excludes("frontend/node_modules/react/index.js", ["frontend/node_modules"])
    assert not docker_excludes("app/.env", [".env"]) and docker_excludes(".env", [".env"])
    assert not docker_excludes("app/.env", ["**/.env", "!app/.env"])
