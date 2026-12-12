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
    finally:
        monkeypatch.delenv("FRONTEND_DIR")
        importlib.reload(main)


# ---- findings 13-15: limits, docs, price control, headers
def test_docs_hidden_in_production():
    code = ("from fastapi.testclient import TestClient\nfrom app.main import app\n"
            "c = TestClient(app)\nprint(c.get('/docs').status_code, c.get('/openapi.json').status_code)")
    r = run_py(code, ENV="production", SECRET_KEY="x" * 40, DATABASE_URL="sqlite:///:memory:")
    assert r.stdout.split()[-2:] == ["404", "404"], r.stderr[-300:]
