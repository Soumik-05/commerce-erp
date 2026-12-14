"""The deployment files (roadmap 0.2.9): images pinned by version and digest, nothing runs as root, and Dependabot
keeps the pins fresh. Pure file checks; the running stack is checked by scripts/ci_docker.sh (CI's docker job)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
# name:exact-version-tag@sha256:digest; the tag starts with a full version (16.16, 3.13.18), never latest or 22-slim
PINNED = re.compile(r"^(?P<name>[a-z0-9./_-]+):(?P<tag>\d+\.\d+(\.\d+)?[A-Za-z0-9._-]*)@sha256:[0-9a-f]{64}$")


def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def dockerfile_froms() -> list[str]:
    lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    return [ln.split()[1] for ln in lines if ln.startswith("FROM ")]


def test_the_pattern_accepts_only_a_version_tag_with_its_digest():
    digest = "@sha256:" + "a" * 64
    for good in ("postgres:16.16-trixie", "python:3.13.18-slim-trixie", "nginxinc/nginx-unprivileged:1.30.6-alpine"):
        assert PINNED.match(good + digest), good
    for bad in ("postgres:16" + digest, "node:22-slim" + digest, "python:latest" + digest, "postgres:16.16",
                "postgres:16.16@sha256:abc", "postgres@sha256:" + "a" * 64):
        assert not PINNED.match(bad), bad


def test_every_base_image_is_pinned_by_version_and_digest():
    images = dockerfile_froms() + [s["image"] for s in compose()["services"].values() if "image" in s]
    assert len(images) >= 5
    assert [i for i in images if not PINNED.match(i)] == []
    by_name: dict[str, set[str]] = {}
    for i in images:                                  # one pin per image: db and roles use the same postgres
        by_name.setdefault(PINNED.match(i)["name"], set()).add(i)
    assert {n: p for n, p in by_name.items() if len(p) > 1} == {}


def test_the_image_runs_as_a_user_that_is_not_root():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    final_stage = text[text.rindex("\nFROM "):]
    users = re.findall(r"^USER\s+(\S+)", final_stage, re.M)
    assert users and users[-1] not in ("root", "0", "0:0")


def test_services_built_from_the_dockerfile_do_not_override_the_user():
    for name, s in compose()["services"].items():
        assert str(s.get("user", "")).split(":")[0] not in ("root", "0"), name


def test_dependabot_updates_every_ecosystem_weekly_with_minor_and_patch_grouped():
    cfg = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert cfg["version"] == 2
    updates = {(u["package-ecosystem"], u["directory"]): u for u in cfg["updates"]}
    assert set(updates) == {("docker", "/"), ("docker-compose", "/"), ("pip", "/"), ("npm", "/frontend"),
                            ("github-actions", "/")}
    for key, u in updates.items():
        assert u["schedule"]["interval"] == "weekly", key
        groups = list(u.get("groups", {}).values())
        assert any(sorted(g.get("update-types", [])) == ["minor", "patch"] for g in groups), key
