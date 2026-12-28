-- Least-privilege runtime role. Run as the database owner AFTER migrations:
--   psql -v app_password="$APP_DB_PASSWORD" -f db/roles.sql -d "$PG_ADMIN_URL"   (options before the URL: Windows psql ignores any after it)
-- Migrations keep running as the owner; the API connects as erp_app, which cannot DELETE
-- anything, cannot UPDATE the append-only tables, and cannot TRUNCATE or alter schema.
SELECT format('CREATE ROLE erp_app LOGIN PASSWORD %L', :'app_password')
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'erp_app') \gexec
SELECT format('ALTER ROLE erp_app PASSWORD %L', :'app_password') \gexec
ALTER ROLE erp_app SET statement_timeout = '30s';
SELECT format('GRANT CONNECT ON DATABASE %I TO erp_app', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO erp_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO erp_app;
REVOKE UPDATE ON stock_ledger, stock_reservations, journal_entries, journal_lines, audit_log, invoices, invoice_lines,
  receipt_allocations, sales_return_lines, credit_notes, credit_note_lines, customer_refunds FROM erp_app;
  -- append-only; invoices since roadmap 1.5, receipt allocations since 1.6, returns' lines, credit notes and refunds
  -- since 1.7
REVOKE ALL ON alembic_version FROM erp_app;
GRANT SELECT ON alembic_version TO erp_app;   -- the API refuses to start unless the database is at its head (R15)
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO erp_app;
-- tables created by future migrations
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO erp_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO erp_app;
