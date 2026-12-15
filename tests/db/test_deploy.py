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


def dependabot() -> dict[tuple[str, str], dict]:
    cfg = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert cfg["version"] == 2
    return {(u["package-ecosystem"], u["directory"]): u for u in cfg["updates"]}


def test_dependabot_updates_every_ecosystem_weekly_with_minor_and_patch_grouped():
    updates = dependabot()
    assert set(updates) == {("docker", "/"), ("docker-compose", "/"), ("pip", "/"), ("npm", "/frontend"),
                            ("github-actions", "/")}
    for key, u in updates.items():
        assert u["schedule"]["interval"] == "weekly", key
        groups = list(u.get("groups", {}).values())
        assert any(sorted(g.get("update-types", [])) == ["minor", "patch"] for g in groups), key


def test_dependabot_never_proposes_a_major_upgrade():
    """Majors are steps of their own, done on purpose. Python and the nginx proxy name big releases as minors (3.15 is
    a new language release; an odd nginx minor is the mainline branch, we run stable), so their minors wait too."""
    held = {}
    for key, u in dependabot().items():
        for rule in u.get("ignore", []):
            assert set(rule) == {"dependency-name", "update-types"}, (key, rule)   # never whole versions, silently
            held[key[0], rule["dependency-name"]] = sorted(rule["update-types"])
    assert held == {
        **{(eco, "*"): ["version-update:semver-major"] for eco in ("docker", "docker-compose", "pip", "npm",
                                                                    "github-actions")},
        ("docker", "python"): ["version-update:semver-minor"],
        ("docker-compose", "nginxinc/nginx-unprivileged"): ["version-update:semver-minor"],
    }
    assert any(f.startswith("python:") for f in dockerfile_froms())
    assert compose()["services"]["proxy"]["image"].startswith("nginxinc/nginx-unprivileged:")


def test_the_types_for_node_match_the_node_that_builds_the_ui():
    """@types/node describes one Node release: the one in the Dockerfile's UI stage and CI's ui job."""
    import json
    node = next(f for f in dockerfile_froms() if f.startswith("node:"))
    major = PINNED.match(node)["tag"].split(".")[0]
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert re.fullmatch(rf"\^{major}\.\d+\.\d+", pkg["devDependencies"]["@types/node"])
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r"node-version:\s*\"?(\d+)", ci) == [major]


# --- the reverse proxy in front of the API (deploy/nginx.conf.template)
TEMPLATE = ROOT / "deploy" / "nginx.conf.template"


def block(text: str, header: str) -> str:
    """The body of the first `header { ... }` block (header a regex), braces matched."""
    m = re.search(header + r"\s*\{", text)
    assert m, header
    depth, i = 1, m.end()
    while depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[m.end():i - 1]


def nginx() -> str:
    return "\n".join(ln.split("#", 1)[0] for ln in TEMPLATE.read_text(encoding="utf-8").splitlines())


def https_server() -> str:
    servers = re.findall(r"server\s*\{", nginx())
    assert len(servers) == 2                                 # HTTP (redirect) and HTTPS
    text = nginx()
    second = text.index("server", text.index("listen 8080") + 1)
    return block(text[second:], r"server")


def test_only_the_proxy_is_published_and_only_on_its_tls_and_redirect_ports():
    services = compose()["services"]
    assert {n for n, s in services.items() if s.get("ports")} == {"proxy"}
    targets = sorted(p.rsplit(":", 1)[1] for p in services["proxy"]["ports"])
    assert targets == ["8080", "8443"]
    assert "${HTTPS_PORT:-443}:8443" in services["proxy"]["ports"]


def test_the_api_trusts_forwarded_headers_only_from_the_proxys_fixed_address():
    c = compose()
    proxy_ip = c["services"]["proxy"]["networks"]["edge"]["ipv4_address"]
    assert c["services"]["api"]["environment"]["FORWARDED_ALLOW_IPS"] == proxy_ip
    import ipaddress
    ipam = c["networks"]["edge"]["ipam"]["config"][0]
    subnet, dynamic = ipaddress.ip_network(ipam["subnet"]), ipaddress.ip_network(ipam["ip_range"])
    assert ipaddress.ip_address(proxy_ip) in subnet
    assert dynamic.subnet_of(subnet)
    assert ipaddress.ip_address(proxy_ip) not in dynamic     # never given to a container that starts first (the API)
    assert list(c["services"]["proxy"]["networks"]) == ["edge"]      # the proxy reaches only the API
    for name in ("db", "redis", "migrate", "roles"):                  # never on the published network
        assert "edge" not in c["services"][name]["networks"], name
    assert c["networks"]["backend"]["internal"] is True
    assert "X-Forwarded-For $remote_addr;" in https_server()          # the connecting address; a client's own is dropped


def test_tls_certificate_and_key_are_required_and_mounted_read_only():
    mounts = {m["target"]: m for m in compose()["services"]["proxy"]["volumes"] if isinstance(m, dict)}
    for target, var in (("/etc/nginx/tls/cert.pem", "TLS_CERT_FILE"), ("/etc/nginx/tls/key.pem", "TLS_KEY_FILE")):
        assert mounts[target]["read_only"] is True
        assert mounts[target]["source"].startswith("${" + var + ":?"), target   # compose refuses to start without it
    s = https_server()
    assert re.search(r"listen 8443 ssl;", s)
    assert re.search(r"ssl_protocols TLSv1\.2 TLSv1\.3;", s)


def test_http_only_redirects_to_https_and_https_adds_hsts():
    text = nginx()
    http = block(text, r"server")
    assert "listen 8080;" in http and "proxy_pass" not in http
    assert re.search(r"location / \{\s*return 301 https://\$host:\$\{HTTPS_PORT\}\$request_uri;\s*\}", http)
    assert re.search(r'add_header Strict-Transport-Security "max-age=\d{8,}" always;', https_server())
    assert "server_tokens off;" in text


def test_the_proxy_refuses_bodies_over_the_apps_own_limits_with_the_apps_answer():
    from app.core.bodylimit import TOO_LARGE
    from app.core.config import settings
    from app.modules.imports.router import BODY_LIMIT
    services = compose()["services"]
    default = f"${{MAX_BODY_BYTES:-{settings.max_body_bytes}}}"
    assert services["api"]["environment"]["MAX_BODY_BYTES"] == default       # both read the same value
    assert services["proxy"]["environment"]["MAX_BODY_BYTES"] == default
    s = https_server()
    assert "client_max_body_size ${MAX_BODY_BYTES};" in s
    assert f"client_max_body_size {BODY_LIMIT};" in block(s, r"location /imports/")
    assert "proxy_request_buffering off" not in s       # the whole body is checked before the API sees the request
    too_large = block(s, r"location @too_large")
    assert f"""return 413 '{{"detail":"{TOO_LARGE}"}}';""" in too_large
    assert "error_page 413 = @too_large;" in s


def test_the_proxy_answers_503_like_the_app_while_the_api_is_down():
    from app.core.ratelimit import UNAVAILABLE
    s = https_server()
    assert "error_page 502 503 504 = @unavailable;" in s
    assert "proxy_intercept_errors" not in s            # the API's own answers, 503s included, pass through unchanged
    assert f"""return 503 '{{"detail":"{UNAVAILABLE}"}}';""" in block(s, r"location @unavailable")


def test_the_proxy_gives_up_on_a_stopped_api_within_seconds():
    """The API is on the proxy's Docker network, where a connect takes milliseconds. With nginx's default (60 s), a
    stopped API kept every request waiting a minute for the 503 (R26); scripts/ci_docker.sh times the 503."""
    s = https_server()
    locations = re.findall(r"location\s+(/\S*)\s*\{", s)
    assert sorted(locations) == ["/", "/imports/"]
    for loc in locations:
        b = block(s, r"location\s+" + re.escape(loc))
        assert "proxy_pass $api;" in b, loc
        assert re.findall(r"proxy_connect_timeout\s+(\d+)s;", b) == ["5"], loc


def test_answers_made_by_the_proxy_carry_the_apps_security_headers():
    from app.main import CONTENT_SECURITY_POLICY
    s = https_server()
    for name in ("@too_large", "@unavailable"):
        b = block(s, "location " + name)
        for header in ('X-Content-Type-Options "nosniff"', 'X-Frame-Options "DENY"', 'Cache-Control "no-store"',
                       'Referrer-Policy "no-referrer"', f'Content-Security-Policy "{CONTENT_SECURITY_POLICY}"',
                       "Strict-Transport-Security", "X-Request-ID $request_id"):
            assert f"add_header {header}" in b, (name, header)


def test_only_the_proxys_own_settings_are_substituted_into_the_template():
    env = compose()["services"]["proxy"]["environment"]
    names = set(re.findall(r"\$\{(\w+)\}", nginx()))
    assert names == {"MAX_BODY_BYTES", "HTTPS_PORT"}
    flt = env["NGINX_ENVSUBST_FILTER"]
    assert flt.startswith("^") and flt.endswith("$")                  # the image matches it unanchored (awk ~)
    assert re.fullmatch(flt, "MAX_BODY_BYTES")
    assert all(re.fullmatch(env["NGINX_ENVSUBST_FILTER"], n) for n in names)
    assert not re.fullmatch(env["NGINX_ENVSUBST_FILTER"], "host")      # nginx's own $host stays nginx's


def test_the_proxy_runs_unprivileged_with_a_read_only_filesystem():
    p = compose()["services"]["proxy"]
    assert p["image"].startswith("nginxinc/nginx-unprivileged:")
    assert p["read_only"] is True and p["cap_drop"] == ["ALL"] and "no-new-privileges:true" in p["security_opt"]
    # where it writes (the filled-in template, pid, request bodies over the buffer): tmpfs that the image's user owns
    assert sorted(t.split(":")[0] for t in p["tmpfs"]) == ["/etc/nginx/conf.d", "/tmp"]
    assert all("uid=101,gid=101" in t for t in p["tmpfs"])


# --- the shell scripts (scripts/*.sh)
# A reader that stops early (grep -q or -m, head) closes the pipe while the writer may still be writing; the writer
# dies of SIGPIPE (141) and `set -o pipefail` makes the whole pipeline fail, at random, by how much was left (R26).
EARLY_READER = re.compile(r"(?<!\|)\|(?!\|)\s*(grep\s+(-\w*[qm]\w*|--quiet|--max-count)|head)\b")


def test_the_pattern_finds_a_pipe_into_a_reader_that_stops_early():
    for bad in ('api_log | grep -q "x"', "logs proxy | grep -qF x", "a |grep -m1 x", "images -q s | head -1",
                "ping | grep --quiet PONG"):
        assert EARLY_READER.search(bad), bad
    for good in ('grep -q "x" "$work/log"', "logs | grep -vF x", "a | grep -o x", "a | sed -n 1p", "x || head",
                 "[ -s f ] || grep -qv x f"):
        assert not EARLY_READER.search(good), good


def test_no_script_with_pipefail_pipes_into_a_reader_that_stops_early():
    found = []
    for script in sorted((ROOT / "scripts").glob("*.sh")):
        text = script.read_text(encoding="utf-8")
        if "pipefail" not in text:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if not line.lstrip().startswith("#") and EARLY_READER.search(line):
                found.append(f"{script.name}:{n}: {line.strip()}")
    assert found == []


def test_every_curl_in_the_scripts_has_a_time_limit():
    """A request that stalls (the proxy, Docker's port forwarding) fails the check instead of hanging the run (R26)."""
    calls = []
    for script in sorted((ROOT / "scripts").glob("*.sh")):
        for n, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"(^|[\s($])curl\s", line) and not line.lstrip().startswith("#"):
                calls.append((f"{script.name}:{n}", "--max-time " in line))
    assert calls and [where for where, limited in calls if not limited] == []
