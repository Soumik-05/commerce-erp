# Base images are pinned by exact version and multi-arch digest (roadmap 0.2.9); Dependabot proposes updates
# (.github/dependabot.yml) and tests/db/test_deploy.py refuses an unpinned one.
# --- build the UI (static files), then ship only the result
FROM node:26.15.0-bookworm-slim@sha256:4a5807762790d6e489c993634938788d597859e636be4c5219f4f3690119ba2f AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend .
RUN npm run build

FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY alembic alembic
COPY alembic.ini .
COPY scripts scripts
COPY --from=ui /ui/dist frontend/dist
RUN useradd -m erp && chown -R erp /srv
USER erp
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status==200 else 1)"
# Migrations are NOT run here: the API runs as the least-privilege role erp_app (db/roles.sql) and in production
# refuses to start as the owner or a superuser. Compose runs migrations (`migrate`) and db/roles.sql (`roles`) as
# the owner before the API starts.
# FORWARDED_ALLOW_IPS: the reverse proxy's address, so client IPs (and rate limits) are per user; docker-compose.yml
# sets it to its nginx proxy's fixed address.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
