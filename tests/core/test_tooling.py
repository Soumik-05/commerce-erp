"""The tooling the suite and CI rely on (R16): exact pins, no unused package, and one known third-party warning
filtered, so any other warning in a run is new."""
import configparser
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OTEL = r"ignore:The opentelemetry\._logs module is deprecated:DeprecationWarning:fastapi\.telemetry\._api"


def requirements(name: str) -> list[str]:
    lines = (ln.split("#", 1)[0].strip() for ln in (ROOT / name).read_text(encoding="utf-8").splitlines())
    return [ln for ln in lines if ln and not ln.startswith("-r ")]


def test_every_requirement_is_pinned_to_one_version():
    """A new release (of ruff, say) cannot change a run: Dependabot proposes it as a PR instead."""
    for name in ("requirements.txt", "requirements-dev.txt"):
        loose = [ln for ln in requirements(name) if not re.fullmatch(r"[A-Za-z0-9._-]+(\[[a-z,]+\])?==\d[\w.]*", ln)]
        assert loose == [], name
    assert any(ln.startswith("ruff==") for ln in requirements("requirements-dev.txt"))


def test_pydantic_settings_is_not_installed_since_nothing_uses_it():
    assert not [ln for ln in requirements("requirements.txt") if ln.lower().startswith("pydantic-settings")]
    sources = [p for d in ("app", "scripts", "alembic", "tests") for p in (ROOT / d).rglob("*.py")
               if p != Path(__file__).resolve()]
    assert [p for p in sources if "pydantic_settings" in p.read_text(encoding="utf-8")] == []


def test_only_fastapis_import_of_the_deprecated_opentelemetry_module_is_filtered():
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "pytest.ini", encoding="utf-8")
    filters = [f.strip() for f in cfg["pytest"].get("filterwarnings", "").splitlines() if f.strip()]
    assert filters == [OTEL]          # that message, from that module only: any other warning still shows
