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


# ---- 0.2.2: a lifetime below 1 would end every session as it starts
@pytest.mark.parametrize("name", ["TOKEN_MINUTES", "SESSION_MAX_DAYS"])
@pytest.mark.parametrize("value", ["0", "-5"])
def test_app_refuses_lifetimes_below_one(name, value):
    r = run_py("import app.core.config", SECRET_KEY="k" * 32, **{name: value})
    assert r.returncode != 0 and f"{name} must be at least 1, not {value}" in r.stderr
    assert run_py("import app.core.config", SECRET_KEY="k" * 32, **{name: "1"}).returncode == 0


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
