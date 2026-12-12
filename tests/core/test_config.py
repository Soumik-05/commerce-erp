"""Configuration refuses unsafe settings."""
import pytest

from tests.conftest import run_py


# ---- finding 8: guessable secret
@pytest.mark.parametrize("env", [{}, {"SECRET_KEY": "change-me-in-production"}, {"SECRET_KEY": "short"}])
def test_app_refuses_weak_secret(env):
    r = run_py("import app.core.config", **env)
    assert r.returncode != 0 and "SECRET_KEY" in r.stderr
