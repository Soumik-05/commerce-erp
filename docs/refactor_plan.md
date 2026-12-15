# Step 0.1: modular refactor plan (pure move, zero behaviour change)

Baseline: commit fab34bf, 81 tests passing on PostgreSQL 16 (migrated template database per test), 43 API
operations, 21 tables.
Nothing in this step changes what the API accepts, returns, stores or locks. Code moves; cross-module table access
becomes service calls that run the same SQL.

## Done (2026-12-12)
Step 0.1 is complete: 0b03e86 saved the baselines, then 0fb9892 to afedb1d made stages 0.1.1 to 0.1.11, one
commit each. Every stage passed the full suite on PostgreSQL and SQLite and the comparisons of section 9.

Final tree:
```
app/
  main.py  registry.py  bootstrap.py  maintenance.py
  core/      audit config context db deps errors http idempotency numbering ratelimit router schemas security types
  modules/   identity catalog partners inventory procurement production sales: models schemas service router
             finance: models service router;  imports: service router
tests/
  conftest.py
  core/ identity/ procurement/ production/ sales/ inventory/ imports/ flows/ db/
```
catalog, partners and finance have no test folder yet: flows cover them (section 7).

Proof (details and saved files in `docs/refactor_baseline/`):
- `routes_after.txt` is identical to `routes_before.txt`: 43 operations, same OpenAPI sha256 (keys sorted).
- Permissions, DDL, API transcripts (146 calls) and SQL traces were identical on PostgreSQL and SQLite after every
  stage, including the order of all 51 `SELECT ... FOR UPDATE`.
- `alembic check`: "No new upgrade operations detected"; no migration was edited.
- `pytest -q` on PostgreSQL: 103 passed, which is the 81 baseline tests (same ids) plus 22 tests in
  `tests/core/test_module_boundaries.py`. On SQLite: 86 passed, 17 skipped.
- `ruff check app scripts --select F,E9` is clean. The frontend typecheck, tests (18 passed, 2 skipped) and build
  are unchanged.
- Two differences with no effect: the reports paths are listed in another order in `/openapi.json`, and some
  writes run in another order inside a flush (R18). The move also found R18 and R19 (`docs/risks_register.md`).

## 1. Decision: an `identity` module
Decided: a ninth module, `identity`, owns
- the `tenants` and `users` tables;
- roles and permissions: the role -> permission map (`PERMISSIONS`) and the check `allowed(role, perm)`. Roles
  are the `users.role` column today; there is no roles table yet;
- auth and login: `/auth/register-tenant`, `/auth/login`, `/users`, `/users/{user_id}/deactivate`, `/me`.

It is also where 0.2's password reset, refresh tokens and MFA, and Phase 5's customer accounts, will live.

Core keeps the primitives that hold no data and no policy: password hashing and JWT encode/decode
(`app/core/security.py`), and the FastAPI dependencies `current` and `require` (`app/core/deps.py`).
The one allowed exception to "core imports no module": `core.deps` calls `identity.service.get_user` to load the
user on every request and `identity.service.allowed` for `require(perm)`. Other modules check permissions through
`identity.service.allowed` (a service call), never by reading the permission map.

## 2. Target layout
```
app/
  main.py            app, middleware, exception handler, /health, UI mount, includes every router
  registry.py        imports every models.py so Base.metadata knows all tables (main, alembic/env.py)
  bootstrap.py       CLI, same command: python -m app.bootstrap
  maintenance.py     CLI, same command: python -m app.maintenance purge-idempotency
  core/
    config.py db.py errors.py ratelimit.py types.py
    security.py      password hashing, JWT encode/decode (no roles, no permissions)
    deps.py          current (token -> identity.service.get_user), require (identity.service.allowed)
    context.py       Ctx dataclass (no imports, breaks the deps <-> audit import cycle)
    audit.py         AuditLog model, audit(), list_entries()
    idempotency.py   IdempotencyKey model, run_idempotent(), the router-side _run helper
    numbering.py     DocCounter model, next_number()
    http.py          out(), Idem header, Page params
    schemas.py       shared request models: Line, PaymentIn
    router.py        GET /reports/audit
  modules/
    identity/        tenants, users, roles and permissions, signup, login, users admin, /me
    catalog/ partners/ inventory/ procurement/ production/ sales/ finance/ imports/
      models.py schemas.py service.py router.py     (imports has no models.py)
tests/
  conftest.py  core/ identity/ catalog/ partners/ inventory/ procurement/ production/ sales/ finance/ imports/
  flows/ (cross-module end-to-end)  db/ (migrations, triggers, roles, backups)
```

## 3. Table ownership (21 tables)
| Table | Owner | Notes |
|---|---|---|
| tenants | identity | also holds `po_approval_threshold` (read by procurement) and `gst_rate` (read by sales) |
| users | identity | |
| items | catalog | |
| partners | partners | vendors and customers |
| warehouses | inventory | |
| stock_balances | inventory | only inventory writes it |
| stock_ledger | inventory | append-only; only inventory writes it |
| stock_reservations | inventory | append-only; only inventory writes it (roadmap 1.1) |
| boms | production | |
| bom_lines | production | |
| production_orders | production | |
| purchase_orders | procurement | |
| po_lines | procurement | |
| sales_orders | sales | |
| so_lines | sales | |
| shipments | sales | a sales order's shipments (roadmap 1.3) |
| shipment_lines | sales | |
| accounts | finance | |
| journal_entries | finance | append-only; only finance writes it |
| journal_lines | finance | append-only; only finance writes it |
| doc_counters | core (numbering) | |
| audit_log | core (audit) | append-only |
| idempotency_keys | core (idempotency) | purged by `app/maintenance.py` as the owner role |
| alembic_version | Alembic | no module; `erp_app` has no access (`db/roles.sql:13`) |

Database-level composite FKs across modules (for example `po_lines.item_id -> items`) stay exactly as they are:
they are schema, not code access.

## 4. Old file -> new file mapping

### 4.1 Platform files
| Old | New |
|---|---|
| app/config.py | app/core/config.py (still raises on a weak `SECRET_KEY` at import) |
| app/db.py | app/core/db.py, plus the column helpers from app/models.py: `Qty`, `Money`, `Value`, `Json`, `tfk`, `tenant_unique`, `utcnow` |
| app/security.py `hash_password`, `verify_password`, `create_token`, `decode_token` | app/core/security.py |
| app/security.py `PERMISSIONS`, `allowed` | app/modules/identity/service.py (identity owns roles and permissions) |
| app/deps.py | app/core/deps.py (`Ctx` moves to app/core/context.py and is imported back; `current` loads the user and `require` checks the permission through `identity.service`) |
| app/errors.py | app/core/errors.py |
| app/ratelimit.py | app/core/ratelimit.py (same `limiter` singleton) |
| app/types.py | app/core/types.py |
| app/routers/common.py `out` | app/core/http.py |
| app/main.py, app/bootstrap.py, app/maintenance.py | stay; imports updated |
| alembic/env.py `from app import models` | `from app import registry` |
| scripts/smoke_e2e.py, redteam_probe.py | stay; imports updated (`app.services.sales` -> `app.modules.sales.service`, `app.deps` -> `app.core.deps`) |

### 4.2 Models (app/models.py, 20 classes)
| Class (table) | New file |
|---|---|
| Tenant (tenants), User (users) | app/modules/identity/models.py |
| Item (items) | app/modules/catalog/models.py |
| Partner (partners) | app/modules/partners/models.py |
| Warehouse, StockBalance, StockLedger | app/modules/inventory/models.py |
| BOM, BOMLine, ProductionOrder | app/modules/production/models.py |
| PurchaseOrder, POLine | app/modules/procurement/models.py |
| SalesOrder, SOLine | app/modules/sales/models.py |
| Account, JournalEntry, JournalLine | app/modules/finance/models.py |
| DocCounter | app/core/numbering.py |
| AuditLog | app/core/audit.py |
| IdempotencyKey | app/core/idempotency.py |

Class names, table names, columns, constraint and index names, `__table_args__` order and relationships are copied
unchanged. Every relationship stays inside its own module (BOM.lines, PurchaseOrder.lines, SalesOrder.lines,
JournalEntry.lines).

### 4.3 Services
| Old | New |
|---|---|
| services/core.py `next_number` | app/core/numbering.py |
| services/core.py `audit` | app/core/audit.py |
| services/core.py `run_idempotent` | app/core/idempotency.py |
| services/core.py `ensure_items` | app/modules/catalog/service.py |
| services/core.py `ensure_warehouse` | app/modules/inventory/service.py |
| services/finance.py `CHART`, `CENT`, `seed_accounts`, `post_journal`, `trial_balance`, `profit_and_loss` | app/modules/finance/service.py |
| services/inventory.py `Q2`, `_balance`, `receive`, `issue`, `on_hand` | app/modules/inventory/service.py |
| services/procurement.py `CENT`, `create_po`, `get_po`, `_recent_approved_total`, `approve_po`, `receive_po`, `reject_po`, `cancel_po`, `received_value`, `pay_vendor` | app/modules/procurement/service.py |
| services/production.py `requirements`, `create_order`, `get_order`, `release`, `complete` | app/modules/production/service.py |
| services/sales.py `CENT`, `create_so`, `get_so`, `_move`, `confirm`, `ship`, `invoice`, `receive_payment` | app/modules/sales/service.py |
| services/imports.py `MAX_BYTES`, `MAX_ROWS`, `MAX_ERRORS`, `CENT`, `SHEETS`, `README`, `template_bytes`, `Report`, `_cell`, `_dec`, `_read`, `run_import` | app/modules/imports/service.py |

### 4.4 Routers (43 operations, plus `/` and the `/app` mount, which stay in main.py)
Endpoint function names are kept: they are the OpenAPI operation ids. Tags and prefixes are kept per route (a
router file may hold two `APIRouter` objects to do this).

| Old file | Endpoints (function, method path) | New file, tag |
|---|---|---|
| routers/auth.py | `register_tenant` POST /auth/register-tenant, `login` POST /auth/login, `create_user` POST /users, `deactivate_user` POST /users/{user_id}/deactivate, `me` GET /me; helpers `LOGIN_WINDOW`, `REGISTER_WINDOW`, `DUMMY_HASH`, `_pw`, `_ip` | identity/router.py, "auth" |
| routers/masters.py | `create_item` POST /items, `list_items` GET /items | catalog/router.py, "master data" |
| routers/masters.py | `create_partner` POST /partners, `list_partners` GET /partners | partners/router.py, "master data" |
| routers/masters.py | `create_warehouse` POST /warehouses, `list_warehouses` GET /warehouses | inventory/router.py, "master data" |
| routers/masters.py | `create_bom` POST /boms; helper `_create` (becomes service create functions) | production/router.py, "master data" |
| routers/operations.py | `list_pos`, `get_po`, `pay_po`, `reject_po`, `cancel_po`, `create_po`, `approve_po`, `receive_po` (/purchase-orders...) | procurement/router.py, "operations" |
| routers/operations.py | `list_mos`, `get_mo`, `create_mo`, `mo_requirements`, `release_mo`, `complete_mo` (/production-orders...) | production/router.py, "operations" |
| routers/operations.py | `list_sos`, `get_so`, `create_so`, `confirm_so`, `ship_so`, `invoice_so`, `pay_so` (/sales-orders...) | sales/router.py, "operations" |
| routers/operations.py | helpers `Idem`, `Page` -> core/http.py; `_run` -> core/idempotency.py; `_list`, `_one` -> per-module service list/get functions | |
| routers/reports.py | `stock` GET /reports/stock, `shortages` GET /reports/shortages, `reconcile` GET /reports/stock-ledger/reconcile | inventory/router.py, "reports" |
| routers/reports.py | `trial_balance` GET /reports/trial-balance, `pnl` GET /reports/profit-and-loss | finance/router.py, "reports" |
| routers/reports.py | `audit_log` GET /reports/audit | core/router.py, "reports" |
| routers/imports.py | `template` GET /imports/template, `preview` POST /imports/preview, `commit` POST /imports/commit; `XLSX`, `_read` | imports/router.py, "import" |
| main.py | `health` GET /health, `root` GET / (only when the UI is built) | stays in main.py |

### 4.5 Schemas and response shapers
| Old | New |
|---|---|
| auth.py `RegisterTenant`, `NewUser` (+ `_pw` validator) | identity/schemas.py |
| masters.py `ItemIn` | catalog/schemas.py |
| masters.py `PartnerIn` | partners/schemas.py |
| masters.py `WarehouseIn` | inventory/schemas.py |
| masters.py `BOMLineIn`, `BOMIn` | production/schemas.py |
| operations.py `Line`, `PaymentIn` | core/schemas.py (shared by purchase and sales; one class keeps one OpenAPI component each) |
| operations.py `POIn`, `Receipt`, `ReceiveIn`, `ReasonIn` | procurement/schemas.py |
| operations.py `MOIn` | production/schemas.py |
| operations.py `SOIn` | sales/schemas.py |
| common.py `po_dict` / `mo_dict` / `so_dict` | procurement / production / sales schemas.py |
| types.py `Qty`, `QtyOrZero`, `Price`, `Amount`, `MAX_DOC_TOTAL` | core/types.py |

## 5. Every place one module touches another module's tables today
Each row becomes a service call that runs the same SQL, in the same order, with the same locks and messages.

| # | Where | Who -> whose table | What it does | Becomes |
|---|---|---|---|---|
| 1 | app/services/core.py:30-35 | core -> items | `ensure_items` existence check | `catalog.service.ensure_items` (same 404 and detail) |
| 2 | app/services/core.py:38-41 | core -> warehouses | `ensure_warehouse` | `inventory.service.ensure_warehouse` |
| 3 | app/deps.py:31 | core -> users | load the user on every request | `identity.service.get_user(db, uid)` |
| 4 | app/bootstrap.py:18-24 | CLI -> users, tenants | create first company + admin | `identity.service` functions; same exits and messages |
| 5 | app/routers/masters.py:89-94 | production (BOM) -> items | finished-item and component check | `catalog.service.items_by_ids` |
| 6 | app/services/procurement.py:19-21 | procurement -> partners | vendor lookup | `partners.service.get_partner` (caller keeps the kind check and "Vendor not found") |
| 7 | app/services/procurement.py:22 | procurement -> items (via core) | `ensure_items` | `catalog.service.ensure_items` |
| 8 | app/services/procurement.py:63-64 | procurement -> partners | `SELECT id ... FOR UPDATE` serialising approvals per vendor | `partners.service.lock_partner`, same statement and lock |
| 9 | app/services/procurement.py:65 | procurement -> tenants | approval threshold | `identity.service.tenant_settings` |
| 10 | app/services/procurement.py:80 | procurement -> warehouses (via core) | `ensure_warehouse` | `inventory.service.ensure_warehouse` |
| 11 | app/services/procurement.py:124-130 | procurement -> stock_ledger | value received for a PO | `inventory.service.ledger_value(db, tenant, "PO_RECEIPT", po_id)` |
| 12 | app/services/production.py:29-33 | production -> items, warehouses | finished item and warehouse checks (item first) | `catalog.service.get_item`, `inventory.service.get_warehouse` |
| 13 | app/services/sales.py:18-22 | sales -> partners, warehouses | customer then warehouse checks | `partners.service.get_partner`, `inventory.service.get_warehouse` |
| 14 | app/services/sales.py:23 | sales -> items (via core) | `ensure_items` | `catalog.service.ensure_items` |
| 15 | app/services/sales.py:34 | sales -> tenants | GST rate | `identity.service.tenant_settings` |
| 16 | app/services/imports.py:130-133 | imports -> items, warehouses, partners, boms | existing master data | `catalog.items_by_sku`, `inventory.warehouses_by_code`, `partners.partner_keys`, `production.bom_item_ids` |
| 17 | app/services/imports.py:217-223 | imports -> stock_ledger | opening quantities, other movements | `inventory.service.opening_stock_state` |
| 18 | app/services/imports.py:255-261 | imports -> warehouses, items, partners (writes) | create master data, one flush | `add_warehouse`, `add_item`, `add_partner` (add only; imports keeps the single flush) |
| 19 | app/services/imports.py:262-265 | imports -> boms, bom_lines (writes) | create BOMs | `production.service.add_bom`, then the same flush |
| 20 | app/services/imports.py:270-271 | imports -> accounts (read + write) | create account 3000 if missing | `finance.service.ensure_account` |
| 21 | app/services/imports.py:277 | imports -> stock_balances | total stock value | `inventory.service.stock_value_total` |
| 22 | app/services/imports.py:279-282 | imports -> warehouses + stock_balances | valuation per warehouse | `inventory.service.value_by_warehouse` |
| 23 | app/routers/reports.py:16-22 | inventory report -> items | `/reports/stock` joins items and balances | `inventory.service.stock_report` outer-joins its balance aggregate to `catalog.service.items_selectable(tenant)`: still one SQL statement, so result types and formatting stay identical on SQLite and PostgreSQL |

Calls that are already service-to-service and stay as they are: `procurement -> inventory.receive`,
`procurement -> finance.post_journal`, `production -> inventory.on_hand/issue/receive`,
`sales -> inventory.issue`, `sales -> finance.post_journal`, `imports -> inventory.receive`,
`imports -> finance.post_journal/trial_balance`, `auth -> finance.seed_accounts`. Only finance writes journal
entries today (`app/services/finance.py:29-34`); only inventory writes stock rows (`app/services/inventory.py`).

Permission checks that become `identity.service` calls (identity owns the role -> permission map):
| Where | Today | Becomes |
|---|---|---|
| app/deps.py:39 | `require(perm)` calls `allowed` from `app/security.py` | `identity.service.allowed(role, perm)`; same 403 "Missing permission: {perm}" |
| app/services/procurement.py:58, 115 | admin skips the own-PO and vendor-limit checks on approval; only the creator or an admin may cancel | `identity.service.allowed(ctx.role, "*")` |
| app/services/sales.py:24 | zero-price lines need an admin | `identity.service.allowed(ctx.role, "*")` |
| app/routers/auth.py:87-88, 117 | role list for `POST /users` (422 text lists the roles) and the permission list in `GET /me` | inside identity: `identity.service.role_names()` and `permissions_for(role)`, same 422 text and same `/me` body |

SQL that sits in routers today (moved into its own module's service in that module's stage):
`app/routers/auth.py:55-65, 75, 89-97, 102-110, 116`; `app/routers/masters.py:50-59, 64-113`;
`app/routers/operations.py:66-85` (`_list`, `_one`); `app/routers/reports.py:16-22, 45-54, 60-63`.

## 6. Things that must stay byte-identical
- Error shapes: `HTTPException` answers `{"detail": ...}`, `DomainError` answers `{"error", "detail"}`.
  Routers keep raising the same exception with the same text; services return data and the router decides
  (for example `_create`'s 409 "item already exists", which `frontend/src/errors.ts` maps).
- Order of checks: which error wins when several inputs are wrong (customer before warehouse before items in
  `create_so`; item before warehouse in `create_order`; vendor before items in `create_po`).
- Commit and flush points: `create_mo`, `release_mo` and `confirm_so` commit in the endpoint; `_create` is flush,
  audit, commit; `run_idempotent` commits once; imports flushes at the same three points.
- Locks: `get_po`, `get_order` and `get_so` keep `FOR UPDATE` with `populate_existing`; the vendor lock in
  `approve_po`; stock rows locked in exactly today's order (receipts by item id; production completion locks
  components by item id, then the finished item). That last order can deadlock; it is fixed in 0.1b (risk R7),
  not in this move.
- Permissions: moving `PERMISSIONS` to identity changes no role's rights; every 403 text, the 422 role list of
  `POST /users` and the permission list of `GET /me` stay identical.
- Names that appear in the API: endpoint function names (operation ids), tags, prefixes, pydantic class names
  (OpenAPI components), with one shared `Line` and `PaymentIn`.
- Import-time behaviour: `app.core.config` still refuses a weak `SECRET_KEY` on import; `DUMMY_HASH` is computed
  once; there is one `limiter` and one `settings` object.
- Model registration: `app/registry.py` imports every models.py before mappers configure (string relationships
  such as `"POLine"`) and before `create_all` or Alembic resolve FKs by table name.
- Commands: `python -m app.bootstrap`, `python -m app.maintenance`, `uvicorn app.main:app`, `scripts/smoke_e2e.py`
  and `redteam_probe.py` keep working (CI runs all of them).

## 7. Tests: old -> new (81 tests)
Only imports, `ROOT` paths (one level deeper: `Path(__file__).resolve().parents[2]`), monkeypatch targets and the
`import app.config` string change. No assertion changes. `tests/conftest.py` stays where it is; tests import
`from tests.conftest import ...`.

| New file | Tests (old file) | Count |
|---|---|---|
| tests/core/test_app.py | test_docs_hidden_in_production (security); test_unhandled_error_returns_json_500, test_request_id_is_generated_echoed_and_sanitised, test_built_ui_is_served_from_app (workflow_api) | 4 |
| tests/core/test_config.py | test_app_refuses_weak_secret x3 (security) | 3 |
| tests/core/test_idempotency.py | test_idempotency_key_prevents_double_posting (erp); test_idempotency_key_rejects_different_body_or_user (security) | 2 |
| tests/core/test_audit.py | test_audit_log_records_actions (erp) | 1 |
| tests/core/test_input_bounds.py | test_out_of_range_numbers_are_422_not_500 x7, test_huge_order_total_is_422, test_master_data_bounds (workflow_api) | 9 |
| tests/core/test_tenant_isolation.py | test_tenant_isolation (erp); test_cannot_reference_other_tenants_item_or_warehouse (security); test_lists_are_tenant_scoped_and_permissioned (workflow_api) | 3 |
| tests/core/test_maintenance.py | test_purge_removes_only_old_idempotency_keys (maintenance) | 1 |
| tests/identity/test_auth.py | test_auth_rejects_bad_credentials_and_tokens (erp); test_forged_token_with_old_default_secret_is_rejected, test_login_lockout_after_repeated_failures, test_unknown_and_known_emails_take_similar_time (security); test_token_without_required_claims_is_401_not_500 (workflow_api) | 5 |
| tests/identity/test_signup.py | test_signup_is_rate_limited_and_can_be_disabled, test_long_password_rejected_cleanly_and_emails_are_case_insensitive (security) | 2 |
| tests/identity/test_users.py | test_rbac_and_segregation_of_duties (erp); test_deactivated_user_loses_access_immediately (security); test_me_and_lookup_lists_for_the_ui (workflow_api) | 3 |
| tests/procurement/test_purchase_orders.py | test_list_and_view_purchase_orders, test_reject_po, test_cancel_po_rules (workflow_api) | 3 |
| tests/procurement/test_approval.py | test_large_po_needs_admin (erp); test_splitting_pos_does_not_bypass_approval_limit (security); test_cancelled_po_stops_counting_toward_vendor_limit (workflow_api) | 3 |
| tests/procurement/test_receiving.py | test_over_receipt_rejected (erp) | 1 |
| tests/procurement/test_supplier_payments.py | test_supplier_payment_clears_accounts_payable, test_cannot_pay_for_goods_not_received_and_only_for_received_part, test_supplier_payment_permissions_and_idempotency (workflow_api) | 3 |
| tests/procurement/test_concurrency_postgres.py | test_concurrent_approvals_cannot_bypass_vendor_limit (concurrency_postgres) | 1 |
| tests/production/test_production_orders.py | test_production_blocked_on_material_shortage (erp) | 1 |
| tests/sales/test_sales_orders.py | test_cannot_ship_more_than_stock_and_state_is_rolled_back (erp) | 1 |
| tests/sales/test_concurrency_postgres.py | test_parallel_ship_of_same_order_only_ships_once (concurrency_postgres) | 1 |
| tests/inventory/test_valuation.py | test_weighted_average_cost (erp) | 1 |
| tests/inventory/test_stock_reports.py | test_shortage_report_flags_low_stock (erp) | 1 |
| tests/imports/test_excel_import.py | all 9 functions of test_import.py (test_validation_messages x5) | 13 |
| tests/flows/test_end_to_end.py | test_buy_make_sell_end_to_end (erp); test_gl_inventory_always_equals_stock_valuation, test_line_limit_and_price_control_and_headers (security); test_list_sales_and_production_orders (workflow_api) | 4 |
| tests/db/test_postgres_hardening.py | all 11 tests of test_postgres_hardening.py | 11 |
| tests/db/test_test_database.py | all 4 tests of test_test_database.py (step 0.0b) | 4 |
| **Total** | | **81** |

Changed patch targets: `app.routers.auth.settings` -> `app.modules.identity.router.settings` (the signup check
stays in the router); `app.routers.masters.select` -> `app.modules.catalog.service.select` (0.1.3, where the
`GET /items` query moves into the catalog service). catalog, partners and finance have no tests of their own yet
(they are covered through flows); adding them belongs to later steps, not to this pure move.

## 8. Commit sequence
One stage per commit, in this order. Each commit passes the full checks in section 9. Use `git mv` where a whole
file moves, to keep its history. A module's stage moves its models, service, router and schemas, moves the SQL in
its router into its service, and turns every other place that touches its tables (section 5) into a call to its
service, so after the stage no code outside the module imports its models. Until a code path's own module moves,
it stays in the old files (`app/models.py`, `app/services/`, `app/routers/`), which shrink stage by stage and are
deleted when empty; no re-export shims.

| Commit | Content |
|---|---|
| 0.1.0 | `scripts/api_fingerprint.py` and the baseline files in `docs/refactor_baseline/` (no app change) |
| 0.1.1 | `app/core/`: config, db with column helpers, security (hashing and JWT only), deps, context, errors, ratelimit, types, audit, idempotency, numbering, http, schemas, router (`GET /reports/audit`); `PERMISSIONS` and `allowed` stay in `app/security.py` until 0.1.2 |
| 0.1.2 | identity (tenants, users, `PERMISSIONS`, `allowed`, signup, login, users admin, `/me`; `core.deps` and `bootstrap` go through `identity.service`) |
| 0.1.3 | catalog (items; `ensure_items`) |
| 0.1.4 | partners |
| 0.1.5 | inventory (warehouses, stock balances, stock ledger; `ensure_warehouse`; stock reports) |
| 0.1.6 | procurement |
| 0.1.7 | production (BOMs and production orders) |
| 0.1.8 | sales |
| 0.1.9 | finance (accounts, journals, trial balance, P&L) |
| 0.1.10 | imports |
| 0.1.11 | tests moved to `tests/<module>/` per section 7; `tests/core/test_module_boundaries.py` (an AST scan that fails if module code imports another module's models, if core imports a module other than `core.deps` -> `identity.service`, if a service imports `core.deps`, or if a router runs SQL); `main.py` reduced to wiring; README layout |

Before 0.1.0: step 0.0b (risk R1 in `docs/risks_register.md`, done in fab34bf), so the suite runs with the
production triggers installed.
Right after 0.1.11: step 0.1b fixes risks R2-R7 from the register, one commit each, each with a test that fails
before the fix. They are kept out of 0.1 because they change behaviour.

## 9. Proof that nothing changed
Captured once before 0.1.1 (on PostgreSQL, the production database) and compared after every commit.

1. **Tests:** `pytest -q` on PostgreSQL gives 81 passed. `pytest --collect-only -q` is saved; after the move the
   set of `function[parameters]` names is identical (paths differ) and all pass. The boundary tests from 0.1.11 are
   the only addition.
2. **Schema:** on a fresh database, `alembic upgrade head` then `alembic check` reports
   "No new upgrade operations detected". In addition, `api_fingerprint.py ddl` compiles `CREATE TABLE` and
   `CREATE INDEX` for every table in `Base.metadata` (PostgreSQL dialect, sorted) to
   `docs/refactor_baseline/schema_before.sql`; it must be byte-identical. This also catches changes `alembic check`
   ignores.
3. **Route list:** `api_fingerprint.py routes` writes one sorted `METHOD PATH` line per operation and the OpenAPI
   sha256 to `docs/refactor_baseline/routes_before.txt`; `api_fingerprint.py api` adds, per operation, the required
   permission (read from the `require(...)` dependency) and whether it takes `Idempotency-Key`, to
   `docs/refactor_baseline/api_before.txt`. After: `git diff --no-index` shows nothing. (On FastAPI 0.165 the route
   walk must go through `_IncludedRouter.original_router`; the method and path list is cross-checked against
   `app.openapi()`.)
4. **OpenAPI:** the full document from `app.openapi()` (dev mode, keys sorted) must be identical. This covers
   parameters, request bodies, response codes, operation ids, tags and component names.
5. **Golden transcript:** `api_fingerprint.py transcript` replays a fixed script of 146 calls on a fresh
   database: signup, master data, the full PO cycle including reject, cancel, partial receipt and payments,
   production, the full sales cycle, every report, import preview, commit, re-import and a bad file, permission
   failures, cross-tenant 404s, idempotent retries and a key reused with another body. Status codes and bodies
   are saved with volatile fields masked (tokens, request ids, timestamps). They must be identical, on
   PostgreSQL and on SQLite.
6. **SQL trace:** `api_fingerprint.py sqltrace` records every statement the transcript runs, with parameters, in
   order. `SELECT ... FOR UPDATE` statements keep their exact order (lock order); statements inside one flush are
   sorted, because SQLAlchemy orders unrelated tables in a flush by `module.Class` name, which the move changes.

## 10. Risks during the refactor and how they are handled
- **Import cycles:** `core.deps` -> `identity.service` -> `core.audit` -> `Ctx`, and `identity.service` ->
  `finance.service` (chart of accounts on signup). `Ctx` lives in `core/context.py`, which imports nothing.
  Services never import `core.deps` (only routers do), so nothing loops back to it. Module services import other
  modules' `service` only; the dependency graph has no cycle: catalog, partners and finance at the bottom, then
  inventory, production, procurement, sales, identity and imports. The boundary test from 0.1.11 also fails on
  any service importing `core.deps`.
- **Model registration:** forgetting a models.py in `app/registry.py` makes `alembic check` report tables to
  drop. Check 2 catches it.
- **Tests that reach into internals:** the two monkeypatch targets, `ROOT` paths and the subprocess string in
  `test_app_refuses_weak_secret`. Listed in section 7.
- **CI scripts:** `redteam_probe.py` imports `app.services.sales` and `app.deps`; the red-team CI step must still
  report "SUMMARY: 0 of 16".
- **Hidden behaviour in helpers:** `_list` and `_one` are generic over three models; each module gets its own
  copy with the same filters, ordering (`id DESC`), `selectinload(lines)` and paging.
