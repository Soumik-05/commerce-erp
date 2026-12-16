"""Request body limit, and authentication before the body is read (R2)."""
import asyncio
import re
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import FastAPI, Request

from app.core.config import settings
from app.main import app
from tests.conftest import po

MIB = 1024 * 1024
JSON = {"Content-Type": "application/json"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TOO_LARGE = {"detail": "Request body is too large"}


# ---- size limit: 1 MiB by default, 6 MiB under /imports/
def test_an_oversized_body_gets_413_before_authentication_and_the_endpoint_never_runs(client, world):
    w, big = world, b"x" * (MIB + 1)
    r = client.post("/items", content=big, headers=JSON)                        # no token, not JSON either
    assert r.status_code == 413 and r.json() == TOO_LARGE
    assert r.headers["X-Request-ID"] and r.headers["X-Content-Type-Options"] == "nosniff"
    p = po(client, w)
    r = client.post(f"/purchase-orders/{p['id']}/approve", headers=w["h"], content=big)   # takes no body at all
    assert r.status_code == 413 and r.json() == TOO_LARGE
    assert client.get(f"/purchase-orders/{p['id']}", headers=w["h"]).json()["status"] == "draft"
    ok = client.post("/items", headers=w["h"], json={"sku": "NEW", "name": "New item", "kind": "raw", "gst_rate": "18"})
    assert ok.status_code == 201                                                 # normal requests unchanged


def test_an_oversized_chunked_body_gets_413(client, world):
    def chunks():                                                                # no Content-Length: chunked
        for _ in range(3):
            yield b" " * (MIB // 2)
    before = len(client.get("/items", headers=world["h"]).json())
    r = client.post("/items", headers={**world["h"], **JSON}, content=chunks())
    assert r.status_code == 413 and r.json() == TOO_LARGE
    assert len(client.get("/items", headers=world["h"]).json()) == before


def test_imports_still_answer_for_a_file_just_over_5_mb_and_stop_at_6_mib(client, world):
    def send(n):
        return client.post("/imports/preview", headers=world["h"],
                           files={"file": ("big.xlsx", b"PK" + b"0" * n, XLSX)})
    r = send(5 * MIB + 10)                                                       # the endpoint's own answer
    assert r.status_code == 413 and r.json()["error"] == "File is larger than 5 MB"
    r = send(6 * MIB)
    assert r.status_code == 413 and r.json() == TOO_LARGE


def _run_raw(asgi_app, headers, chunks):
    """Calls an ASGI app with a body sent in chunks; returns (status, number of receive() calls)."""
    calls, sent = 0, []

    async def receive():
        nonlocal calls
        calls += 1
        if calls > len(chunks):
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": chunks[calls - 1], "more_body": calls < len(chunks)}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/echo", "raw_path": b"/echo", "root_path": "", "query_string": b"", "headers": headers,
             "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
    asyncio.run(asgi_app(scope, receive, send))
    return next(m["status"] for m in sent if m["type"] == "http.response.start"), calls


def test_a_chunked_body_is_cut_off_at_the_limit_and_a_bad_content_length_is_refused():
    from app.core.bodylimit import BodyLimit
    inner, ran = FastAPI(), []

    @inner.post("/echo")
    async def echo(request: Request):
        ran.append(1)
        return {"n": len(await request.body())}

    limited = BodyLimit(inner, limit=1000)
    assert _run_raw(limited, [], [b"x" * 400] * 2) == (200, 2)
    status, calls = _run_raw(limited, [], [b"x" * 400] * 100)
    assert status == 413 and calls == 3                                         # stopped reading at 1200 bytes
    for bad in (b"12abc", b"-1", b""):
        assert _run_raw(limited, [(b"content-length", bad)], [b""])[0] == 400
    ran.clear()
    assert _run_raw(limited, [(b"content-length", b"1001")], [b"x" * 1001]) == (413, 0)
    assert ran == []                                                            # never reached the endpoint


# ---- authentication before the body
def test_bad_json_without_a_valid_token_gets_401_not_422(client, world):
    bad = b'{"sku": '
    r = client.post("/items", content=bad, headers=JSON)
    assert r.status_code == 401 and r.json() == {"detail": "Not authenticated"}
    assert r.headers["WWW-Authenticate"] == "Bearer"
    r = client.post("/items", content=bad, headers={**JSON, "Authorization": "Bearer not-a-token"})
    assert r.status_code == 401 and r.json() == {"detail": "Invalid or expired token"}
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    expired = jwt.encode({"sub": "1", "tid": 1, "role": "admin", "exp": past}, settings.secret_key, "HS256")
    r = client.post("/items", content=bad, headers={**JSON, "Authorization": f"Bearer {expired}"})
    assert r.status_code == 401 and r.json() == {"detail": "Invalid or expired token"}
    no_tenant = jwt.encode({"sub": "1", "exp": past + timedelta(hours=1)}, settings.secret_key, "HS256")
    r = client.post("/items", content=bad, headers={**JSON, "Authorization": f"Bearer {no_tenant}"})
    assert r.status_code == 401 and r.json() == {"detail": "Invalid token"}
    r = client.post("/items", content=bad, headers={**world["h"], **JSON})      # a valid token: still a 422
    assert r.status_code == 422


def test_every_route_except_login_signup_and_health_refuses_a_missing_token_before_the_body(client):
    public = set()
    for path, ops in app.openapi()["paths"].items():
        for method, op in ops.items():
            if not op.get("security"):
                public.add((method, path))
                continue
            url = re.sub(r"\{[^}]+\}", "1", path)
            r = client.request(method, url, content=b"{not json", headers=JSON)
            assert r.status_code == 401, (method, path, r.status_code, r.text)
    assert public == {("get", "/health"), ("post", "/auth/login"), ("post", "/auth/register-tenant"),
                      ("post", "/auth/password-reset/request"), ("post", "/auth/password-reset/confirm"),  # 0.2.1
                      ("post", "/auth/refresh"), ("post", "/auth/logout"),  # 0.2.2: the refresh cookie, not a token
                      ("post", "/auth/login/code"), ("post", "/auth/login/enrol"),  # 0.2.3: the login's second
                      ("post", "/auth/login/enrol/confirm")}                         # step, with its mfa_token
    r = client.post("/auth/register-tenant", content=b"{not json", headers=JSON)   # public: still validated
    assert r.status_code == 422
