"""App-wide behaviour: error handling, request ids, docs and the built UI."""
from tests.conftest import run_py


def test_unhandled_error_returns_json_500(client, world, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.modules.catalog import service as catalog_service

    def boom(*a, **k):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr(catalog_service, "select", boom)
    r = TestClient(app, raise_server_exceptions=False).get("/items", headers=world["h"])
    assert r.status_code == 500 and r.json()["error"] == "Internal server error"
    assert r.json()["request_id"] == r.headers["X-Request-ID"] and "secret" not in r.text


def test_a_deadlock_or_serialization_failure_answers_409_please_retry(client, world, monkeypatch):
    """Safety net: should PostgreSQL still abort a transaction as a deadlock (40P01) or a serialization failure
    (40001), the caller gets 409 and can retry, not a 500. Other database errors stay 500."""
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from app.main import app
    from app.modules.sales import service as sales

    class Orig(Exception):
        def __init__(self, pgcode):
            self.pgcode = pgcode

    def fail_with(pgcode):
        def boom(*a, **k):
            raise sa.exc.OperationalError("SELECT 1", {}, Orig(pgcode))
        return boom

    so = client.post("/sales-orders", headers=world["h"], json={"customer_id": world["cust"], "warehouse_id": world["wh"],
                     "lines": [{"item_id": world["widget"], "qty": "1", "unit_price": "50"}]}).json()
    for pgcode in ("40P01", "40001"):
        monkeypatch.setattr(sales, "confirm", fail_with(pgcode))
        r = client.post(f"/sales-orders/{so['id']}/confirm", headers=world["h"])
        assert r.status_code == 409 and r.json() == {
            "error": "Another request changed the same data at the same moment; please retry", "detail": None}
    monkeypatch.setattr(sales, "confirm", fail_with("23505"))
    r = TestClient(app, raise_server_exceptions=False).post(f"/sales-orders/{so['id']}/confirm", headers=world["h"])
    assert r.status_code == 500 and r.json()["error"] == "Internal server error"


def test_request_id_is_generated_echoed_and_sanitised(client):
    r = client.get("/health")
    assert len(r.headers["X-Request-ID"]) == 32
    assert client.get("/health", headers={"X-Request-ID": "trace-1234abcd"}).headers["X-Request-ID"] == "trace-1234abcd"
    bad = client.get("/health", headers={"X-Request-ID": "x" * 200}).headers["X-Request-ID"]
    assert bad != "x" * 200 and len(bad) == 32
    assert client.get("/health").headers["X-Content-Type-Options"] == "nosniff"


# R14 (c), spelled out here so that loosening the policy fails a test.
POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; "
          "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def test_every_answer_carries_a_strict_content_security_policy(client):
    """R14 (c): the browser runs and styles the UI only with this origin's own files, so a script that got into the
    page (an injected tag, a third party) does not run, and nothing loads from elsewhere. Every answer carries it,
    errors and refusals included. Only dev's Swagger UI goes without: it loads from a CDN with an inline script, and
    production has no /docs (test_docs_hidden_in_production)."""
    from app.core.config import settings
    big = b"x" * (settings.max_body_bytes + 1)
    answers = {"health": client.get("/health"), "unknown path": client.get("/nope"), "no token": client.get("/me"),
               "bad body": client.post("/auth/login", data={}), "openapi": client.get("/openapi.json"),
               "too large": client.post("/items", content=big, headers={"Content-Type": "application/json"})}
    assert [r.status_code for r in answers.values()] == [200, 404, 401, 422, 200, 413]
    for name, r in answers.items():
        assert r.headers.get("Content-Security-Policy") == POLICY, name
    for path in ("/docs", "/docs/oauth2-redirect"):
        r = client.get(path)
        assert r.status_code == 200 and "Content-Security-Policy" not in r.headers, path


def test_built_ui_is_served_from_app(tmp_path, monkeypatch):
    import importlib

    import app.main as main
    (tmp_path / "index.html").write_text("<html>ERP UI</html>")
    monkeypatch.setenv("FRONTEND_DIR", str(tmp_path))
    try:
        m = importlib.reload(main)
        from fastapi.testclient import TestClient
        c = TestClient(m.app)
        assert "ERP UI" in c.get("/app/").text
        assert c.get("/", follow_redirects=False).headers["location"] == "/app/"
        assert c.get("/app/").headers["X-Content-Type-Options"] == "nosniff"
        assert c.get("/app/").headers["Content-Security-Policy"] == POLICY
    finally:
        monkeypatch.delenv("FRONTEND_DIR")
        importlib.reload(main)


# ---- findings 13-15: limits, docs, price control, headers
def test_docs_hidden_in_production():
    code = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
            "c = TestClient(app)\nprint(c.get('/docs').headers['content-security-policy'])\n"
            "print(c.get('/docs').status_code, c.get('/openapi.json').status_code)")
    r = run_py(code, ENV="production", SECRET_KEY="x" * 40, DATABASE_URL="sqlite:///:memory:")
    assert r.stdout.split()[-2:] == ["404", "404"], r.stderr[-300:]
    assert POLICY in r.stdout.splitlines()                      # in production /docs is only a 404, with the policy
