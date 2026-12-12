# Step 0.1 baselines (captured before the modular refactor)

Captured at commit fab34bf with `scripts/api_fingerprint.py`, on PostgreSQL 16 and SQLite. After every stage of
the refactor the same commands must produce byte-identical output (`git diff --no-index` empty).

| File | What | Command |
|---|---|---|
| routes_before.txt | every operation as `METHOD PATH`, sorted, then the sha256 of the full OpenAPI document (dev mode, keys sorted) | `python scripts/api_fingerprint.py routes` |
| api_before.txt | per operation: required permission, `Idempotency-Key` header, operation id, tags, status code | `python scripts/api_fingerprint.py api` |
| schema_before.sql | `CREATE TABLE` / `CREATE INDEX` for every table in `Base.metadata` (PostgreSQL dialect, sorted) | `python scripts/api_fingerprint.py ddl` |
| transcript_postgres_before.json, transcript_sqlite_before.json | 146 API calls on an empty database (signup, master data, PO / production / sales cycles, reports, imports, permission failures, cross-tenant 404s, idempotent retries): status and body of each, tokens and timestamps masked | `DATABASE_URL=<empty db> python scripts/api_fingerprint.py transcript` |
| sqltrace_postgres_before.txt, sqltrace_sqlite_before.txt | every SQL statement those calls run, with parameters, in order; `SELECT ... FOR UPDATE` locks keep their order, statements inside one flush are sorted | `DATABASE_URL=<empty db> python scripts/api_fingerprint.py sqltrace` |
| pytest_before.txt | full suite on PostgreSQL (81 passed) and the collected test ids | `pytest -q` with `TEST_DATABASE_URL` set |

For PostgreSQL the empty database is a fresh `CREATE DATABASE` followed by `alembic upgrade head`; after that,
`alembic check` reports "No new upgrade operations detected". For SQLite the app creates the tables at startup.
