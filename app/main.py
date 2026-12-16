import logging
import os
import re
import time
import uuid
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import registry  # noqa: F401  (every table, before create_all)
from app.core import mail, ratelimit
from app.core import router as core_router
from app.core.bodylimit import BodyLimit
from app.core.config import settings
from app.core.db import Base, SessionLocal, engine, schema_problem, unsafe_role
from app.core.errors import RETRY_MESSAGE, DomainError, is_retryable
from app.modules.catalog.router import router as catalog_router
from app.modules.finance.router import periods as finance_periods
from app.modules.finance.router import router as finance_router
from app.modules.identity.router import company as identity_company
from app.modules.identity.router import router as identity_router
from app.modules.imports.router import BODY_LIMIT as IMPORT_BODY_LIMIT
from app.modules.imports.router import router as imports_router
from app.modules.inventory.router import reports as inventory_reports
from app.modules.inventory.router import router as inventory_router
from app.modules.partners.router import router as partners_router
from app.modules.procurement.router import reports as procurement_reports
from app.modules.procurement.router import router as procurement_router
from app.modules.production.router import operations as production_operations
from app.modules.production.router import router as production_router
from app.modules.sales.router import reports as sales_reports
from app.modules.sales.router import router as sales_router
from app.modules.taxes.router import router as taxes_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("erp")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.is_production:
        if problem := unsafe_role(engine):  # R3: the API runs only as erp_app (db/roles.sql)
            raise RuntimeError(f"Refusing to start: {problem}; connect the API as erp_app (db/roles.sql)")
    if problem := schema_problem(engine):  # R15: PostgreSQL's schema comes from Alembic only, in every mode
        raise RuntimeError(f"Refusing to start: {problem}")
    if engine.dialect.name == "sqlite" and not settings.is_production:
        Base.metadata.create_all(engine)  # quick local runs on SQLite (no triggers there)
    try:
        email = mail.sender()  # EMAIL_BACKEND and its settings, checked now rather than at the first email
    except ValueError as e:
        raise RuntimeError(f"Refusing to start: {e}") from None
    if not email.enabled:
        log.warning("Email is off (EMAIL_BACKEND=disabled): features that need email answer 503")
    try:
        ratelimit.check_at_startup()  # RATE_LIMIT_BACKEND and REDIS_URL, checked now rather than at the first sign-in
    except ValueError as e:
        raise RuntimeError(f"Refusing to start: {e}") from None
    yield


prod = settings.is_production
app = FastAPI(title="Manufacturing ERP", version="0.2.0", lifespan=lifespan,
              docs_url=None if prod else "/docs", redoc_url=None, openapi_url=None if prod else "/openapi.json")
# Order = path order of the OpenAPI document (docs/refactor_baseline/README.md)
for r in (identity_router, identity_company, catalog_router, partners_router, inventory_router, production_router, procurement_router,
          production_operations, sales_router, inventory_reports, procurement_reports, sales_reports,
          taxes_router, finance_router, finance_periods, core_router.router,
          imports_router):
    app.include_router(r)
if not prod:
    app.include_router(core_router.dev)  # GET /dev/outbox: the emails the outbox backend kept


# Inside request_context (added below, so outside this one): a 413 still gets the request id and security headers.
app.add_middleware(BodyLimit, limit=settings.max_body_bytes, overrides={imports_router.prefix + "/": IMPORT_BODY_LIMIT})

if settings.cors_origins:  # only when a browser UI on another origin needs the API
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["*"],
                       allow_credentials=True,  # the refresh cookie; never with "*" (core.config refuses it)
                       allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Requested-With"])


_RID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# R14 (c): the browser runs and styles the UI only with this origin's own files (no inline or third-party script or
# style, no eval, no data: images), it talks only to this origin, nothing frames it, no plugins, no <base>, and forms
# post only here. Dev's Swagger UI (/docs; none in production) loads from a CDN with an inline script, so it goes
# without. The proxy's own answers carry the same policy (deploy/nginx.conf.template).
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
                           "font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                           "frame-ancestors 'none'")
_WITHOUT_POLICY = set() if prod else {app.docs_url, app.swagger_ui_oauth2_redirect_url}


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request id (accepted from the proxy only if well-formed), access log line, security headers."""
    rid = request.headers.get("X-Request-ID", "")
    rid = rid if _RID.match(rid) else uuid.uuid4().hex
    request.state.request_id = rid
    start = time.perf_counter()
    try:
        resp = await call_next(request)
    except Exception:
        log.exception("unhandled error rid=%s %s %s", rid, request.method, request.url.path)
        resp = JSONResponse(status_code=500, content={"error": "Internal server error", "request_id": rid})
    log.info("rid=%s %s %s -> %s %.0fms", rid, request.method, request.url.path, resp.status_code,
             (time.perf_counter() - start) * 1000)
    resp.headers.update({"X-Request-ID": rid, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                         "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if request.url.path not in _WITHOUT_POLICY:
        resp.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    return resp


@app.exception_handler(DomainError)
async def domain_error(_: Request, exc: DomainError):
    if exc.status >= 500:
        log.error("domain error: %s %s", exc.message, exc.detail)
    return JSONResponse(status_code=exc.status, content={"error": exc.message, "detail": exc.detail})


@app.exception_handler(DBAPIError)
async def database_error(request: Request, exc: DBAPIError):
    """A deadlock or serialization failure: 409, the client may retry. Any other database error stays a 500."""
    if not is_retryable(exc):
        raise exc
    log.warning("retryable database error rid=%s %s %s: %s", getattr(request.state, "request_id", "-"),
                request.method, request.url.path, exc.orig.pgcode)
    return JSONResponse(status_code=409, content={"error": RETRY_MESSAGE, "detail": None})


# The built UI (frontend/dist) is served from /app on the same origin as the API: no CORS, one deployment.
_UI = Path(os.getenv("FRONTEND_DIR", Path(__file__).resolve().parent.parent / "frontend" / "dist"))
if (_UI / "index.html").is_file():
    app.mount("/app", StaticFiles(directory=_UI, html=True), name="ui")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/app/")


@app.get("/health")
def health():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return {"status": "ok"}
