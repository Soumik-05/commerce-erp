# Roadmap: omnichannel F&B commerce ERP

Goal: a back office for a packaged-food brand that sells on Flipkart, Amazon, its own website and offline stores,
plus an AI assistant: NL2SQL for staff on a read-only role, and guarded intents with fixed, customer-scoped queries
for customers. A storefront comes later and must plug in as one more sales channel, with no ERP changes.

Starting point (commit e3a8e59): a multi-tenant manufacturing core (purchase, production, sales, books, Excel
import, PO screens) with 77 tests passing on PostgreSQL 16.

## How every step is delivered
- One small step per commit (a step may take a few commits). The acceptance tests listed are the definition of
  done and are written first or alongside the code.
- Before every commit: the full suite passes on PostgreSQL, `alembic check` is clean, and
  `ruff check app scripts --select F,E9` is clean. Every schema change has its own migration.
- Existing guarantees are never weakened: append-only ledger, journals and audit log; balanced books; tenant
  isolation with composite FKs; idempotency keys; row locks before state changes; no negative stock;
  least-privilege `erp_app` role. Money and quantities stay `Decimal`.
- A step that changes existing behaviour says so and updates the affected tests explicitly, in the same commit.
- Known problems are tracked in `docs/risks_register.md`; the commit that fixes one updates its status there.

## Phase 0: foundation

### 0.0b Run the main suite on the migrated schema (risk R1)
Today 66 of the 77 tests run on a schema made by `Base.metadata.create_all` (`tests/conftest.py:19-20`), which
has no append-only triggers, no balanced-journal trigger and no `alembic_version`. A change that updates a ledger
row passes the suite and fails in production. On PostgreSQL, build the test schema the way production does: run
`alembic upgrade head` once into a template database, then give each test a fresh database cloned from it
(`CREATE DATABASE ... TEMPLATE`). Cloning, rather than emptying tables, is needed because the triggers block
TRUNCATE and DELETE by design. SQLite keeps `create_all`.
- Acceptance: during the run the test database has the 9 `trg_*` triggers and `alembic_version` at head; a new
  test proves an `UPDATE stock_ledger` inside an API-level test session fails; the 77 tests still pass on
  PostgreSQL and SQLite; suite time before and after is recorded.

### 0.1 Modular refactor: pure move, zero behaviour change
Split `app/models.py`, `app/services/`, `app/routers/` into `app/core/` and `app/modules/<module>/`, replace every
cross-module table access with a service call, and move tests to `tests/<module>/`. Detailed plan, file mapping
and proof: `docs/refactor_plan.md`.
- Acceptance: the same 81 tests (same names and parameters) pass on PostgreSQL; `alembic check` reports no
  differences and the metadata DDL dump is byte-identical; the route list (method, path, permission) is
  identical before and after; the full OpenAPI document and a golden API transcript are identical; a new
  module-boundary test fails if a module imports another module's models or a router runs SQL.

### 0.1b Risk fixes right after the refactor (R2-R7)
The Medium risks from `docs/risks_register.md`, one commit each, each with a test that fails before the fix. They
change behaviour, so they are kept out of the pure move; each commit message states the change. Fix plans and
tests are in the register.
- R2: request body size limit, 413 before authentication and before JSON parsing.
- R3: the API runs only as `erp_app`; in production it refuses to start as the owner or a superuser.
- R4: signup off by default in production.
- R5: limiter interface; bounded in-memory version; hard lockout keyed on email plus IP.
- R6: new permission `purchase.approve` for admin and a new `approver` role; purchasers lose approval; no
  self-approval and the 24h cumulative per-vendor limit stay.
- R7: every stock row of a document locked up front in one sorted pass; deadlocks answer 409, not 500.
- Acceptance: each risk's tests from the register pass on PostgreSQL, and the register marks the risk fixed with
  its commit.

### 0.1c Make CI green
The GitHub Actions run on cc14a08 failed in two jobs (test and docker; pitr and ui passed). One commit per item.
- R20: CI installs the PostgreSQL 16 client tools (PGDG) and puts them first on PATH where backup and restore run;
  `backup.sh` and `restore_test.sh` refuse client tools newer than the server.
- R21: `scripts/smoke_e2e.py` calls a running API over HTTP with the Python standard library only, so it runs in the
  production image; the PostgreSQL hardening test starts a real uvicorn server for it.
- The test client uses `httpx2` (pinned in `requirements-dev.txt`) instead of the deprecated `httpx`.
- GitHub actions on versions that do not run on the deprecated Node 20.
- The compose stack (db -> migrate -> roles -> api as `erp_app`) run once locally with Docker, and the smoke test
  against it (R3 for real).
- Acceptance: the four CI jobs pass from a clean checkout; the full suite passes on PostgreSQL; the register marks
  R20 and R21 fixed with their commits.

### 0.2 Close the README "known gaps"
Each item is a separate step, in this order. Decided 2026-12-13: email and password reset (0.2.1), MFA and the smoke
test's TOTP secret (0.2.3), accounts payable at the supplier bill with its tolerances and accounts (0.2.7), and the
frontend screens and their order (0.2.8).

**0.2.1 Email and password reset.** Email goes through an `EmailSender` interface in `app/core`. Development and
tests: an outbox, emails saved to a table (owned by core, like `audit_log`) that admins can read in development
only; no network. Production: SMTP, configured from settings (`.env`, never committed). `.dockerignore` gets
`**/.env`, so no `.env` file reaches an image (the Dockerfile copies `app/` and `scripts/` whole), as `.gitignore`
keeps it out of git. Password reset: `POST /auth/password-reset/request` and `/confirm`; the email carries a reset
link whose token is random, single use, expires in 30 minutes and is stored only as a hash; requests are rate
limited per email and per IP, and the answer is the same whether or not the email exists (no account enumeration).
- Acceptance: an unknown email gets the same response and similar timing as a known one; a token works once;
  an expired token fails; the old password stops working; the database holds only token hashes; a deactivated
  user cannot reset; tests read the link from the outbox and make no network call; only admins can read the
  outbox, and not in production; `.dockerignore` excludes `.env` in every folder.
- Decided 2026-12-13, before coding: `EMAIL_BACKEND` is `smtp`, `outbox` or `disabled`. Outside production it
  defaults to `outbox`; in production it must be set, `outbox` is refused, and `smtp` needs `SMTP_HOST`, `SMTP_FROM`
  and an https `PUBLIC_URL` (the API refuses to start otherwise). `disabled` is allowed, logged at startup, and the
  reset request then answers 503 "Password reset by email is not configured; ask an administrator". The CI docker
  job and the production-mode tests set `disabled`. A reset ends every session: `users.password_changed_at`, and any
  token issued before it gets 401. The "Forgot password?" link and the reset screen are built in this step.
- Status: done 2026-12-13 (commits "Keep .env files in every folder out of the Docker image", "Send email through
  EMAIL_BACKEND: smtp, a development outbox, or disabled", "Reset a forgotten password by email; a reset ends every
  session", "Forgot-password and reset-password screens"). Tests: `tests/core/test_config.py`,
  `tests/core/test_mail.py`, `tests/identity/test_password_reset.py`, `frontend/src/test/reset.test.tsx`.

**0.2.2 Refresh tokens.** Short access token (15 min) and a rotating refresh token (stored hashed, one family per
login). Reusing an old refresh token revokes the family; logout, deactivation and a password reset revoke all of a
user's tokens (a reset already ends access tokens issued before it, since 0.2.1).
The UI keeps the refresh token in an httpOnly cookie and the access token in memory only (R14).
- Acceptance: refresh returns a new pair and invalidates the old refresh token; replaying it revokes the family
  (the newer token stops working too); a deactivated user cannot refresh; access tokens still carry no
  authority beyond the user row (role is read from the database).
- Decided 2026-12-13, before coding: logout ends this device's session only, and `POST /auth/logout-all` ends all of
  them. Every request checks the session its access token names (sid), so an ended session stops at once. A refresh
  token lasts 12 hours unused (`REFRESH_IDLE_HOURS`), a session 7 days (`SESSION_MAX_DAYS`). A rotated token presented
  again within `REFRESH_REUSE_GRACE_SECONDS` (10) gets the same successor back (a lost response); the successor is
  an HMAC of the old token under a key from `SECRET_KEY`, so only hashes are stored. Any reuse after the window, or
  after the successor was used, ends the whole session. Refresh and logout need `X-Requested-With` (CSRF).
- Status: done 2026-12-13 (commits "Login sessions: every access token names its session, checked on each
  request", "Rotating refresh tokens in an httpOnly cookie, with reuse detection", "UI keeps the access token in
  memory and renews it with the refresh cookie; 15-minute access tokens"). Fixes R14 (b). Tests:
  `tests/identity/test_sessions.py`, `tests/identity/test_refresh.py`, `tests/core/test_config.py`,
  `tests/db/test_postgres_hardening.py`, `frontend/src/test/session.test.tsx`.

**0.2.3 MFA (TOTP).** TOTP (RFC 6238, any authenticator app), enrolled with a confirmation code, plus 10 one-time
backup codes stored hashed; a two-step login (password, then code) for a user with MFA. Required for the admin
and approver roles, which must enrol at their next login; optional for the other roles. An admin can reset a
user's MFA (audited). TOTP attempts are rate limited. The login screen gets the code step and the enrolment
screen in this step, since admins could not log in through the UI otherwise.
- Behaviour change: every admin and approver login needs a code. The test helpers (`signup` and `login` in
  `tests/conftest.py`), `redteam_probe.py` and `scripts/api_fingerprint.py` enrol and answer codes; existing
  assertions stay.
- Smoke test: `scripts/smoke_e2e.py` logs in with codes it computes from `SMOKE_TOTP_SECRET`, the smoke admin's
  base32 TOTP secret, with the standard library only (RFC 6238 with `hmac`). The value is never committed: locally
  it is only in `.env` (git-ignored), in CI it is a GitHub Actions secret. The CI docker job enrols its fresh smoke
  admin with that secret, so `app.bootstrap` gets a way to enrol a new admin with a TOTP secret read from the
  environment (never from the command line). Replayed codes are refused, so a run in the same 30-second step as
  the previous one waits for the next code. How to set it (the README documents this when the step is built):
  - generate a value (20 random bytes in base32):
    `python -c "import base64, secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())"`
  - locally: add `SMOKE_TOTP_SECRET=<value>` to `.env`, enrol the smoke admin with the same value (`app.bootstrap`
    for a new admin, or the secret the enrolment screen shows), and load `.env` into the shell that runs the
    script (`set -a; . ./.env; set +a`);
  - CI: in GitHub, Settings > Secrets and variables > Actions > New repository secret named `SMOKE_TOTP_SECRET`
    (or `gh secret set SMOKE_TOTP_SECRET`); the docker job passes it to the bootstrap and smoke steps. GitHub does
    not give secrets to workflows run for pull requests from forks.
- Acceptance: an admin or approver without MFA can do nothing but enrol; login without the code fails when MFA is
  on; wrong and replayed codes fail; each backup code works once and only hashes are stored; an MFA reset is in
  the audit log and the user enrols again; other roles can turn MFA off only with a fresh code, admins and
  approvers cannot; brute force on the code is rate limited; the smoke test passes with `SMOKE_TOTP_SECRET` in the
  hardening test and in the CI docker job.
- Decided 2026-12-13: the TOTP secret is encrypted (AES-256-GCM) under a required `MFA_ENCRYPTION_KEY`; each stored
  secret names its key, `MFA_ENCRYPTION_KEYS_OLD` decrypts only, and `python -m app.maintenance rotate-mfa-key`
  re-encrypts every secret with the current key. A lost-device recovery command (`reset-mfa`) for the DB owner. CI
  generates a throwaway `MFA_ENCRYPTION_KEY`; only `SMOKE_TOTP_SECRET` is a repository secret. The enrolment screen
  draws the QR code in the browser. Backup codes (80 random bits each) are stored as a plain SHA-256, with no key,
  so a key rotation leaves them working.
- Status: done 2026-12-13 (commits "Two-factor authentication (TOTP) for users who turn it on", "Two-factor
  authentication required for admins and approvers", "Sign-in screens for two-factor: the code step, setup with a QR
  code, backup codes"). The screens to turn two-factor on or off for the other roles and an admin's reset come with
  the user admin screens (0.2.8); the API has them. Tests: `tests/identity/test_mfa.py`,
  `tests/identity/test_mfa_required.py`, `tests/identity/test_bootstrap.py`, `tests/core/test_config.py`,
  `tests/core/test_maintenance.py`, `tests/core/test_smoke_script.py`, `tests/db/test_postgres_hardening.py`,
  `frontend/src/test/mfa.test.tsx`, `frontend/src/test/live.test.ts`.

**0.2.4 Redis-backed rate limiting.** A Redis version (production, selected by `REDIS_URL`) behind the limiter
interface from 0.1b (R5); the in-memory version stays for tests and dev. Keys expire with the window, so memory
cannot grow without bound.
- Acceptance: the existing lockout and signup tests pass on both versions; two app instances sharing one Redis
  enforce one combined limit; with Redis down the API answers 503 on login instead of failing open.
- Decided 2026-12-13, before coding: limits are checked and counted in one atomic step (R22, found while designing
  this step). `RATE_LIMIT_BACKEND` is `memory` or `redis`: `memory` outside production when unset; in production it
  must be set (`memory` only for a single process, logged); `redis` needs `REDIS_URL`, and a `REDIS_URL` with
  `memory` is refused. Redis keys are HMACs of the counter names (no email or IP in Redis), under
  `RATE_LIMIT_PREFIX`. Compose runs Valkey (BSD-3; same protocol and client) with a password, no persistence and
  `maxmemory 128mb` with `allkeys-lru`; the API logs a warning when Redis memory passes 80% of maxmemory.
- Status: done 2026-12-13 (commits "Check and count rate limits in one atomic step", which fixes R22, "Redis rate
  limiter, selected by RATE_LIMIT_BACKEND; 503 when it is down", "Compose and CI run the API with Redis rate
  limits"; R5 (c) done). The existing lockout, signup, reset and two-factor limit tests pass on both versions; two
  instances sharing one Redis keep one limit (in process and as two uvicorn servers, also in a burst); with Redis
  down the limited endpoints answer 503 and the rest of the API works; the CI docker job checks the same on the
  real compose stack. Tests: `tests/core/test_ratelimit.py`, `tests/core/test_ratelimit_servers.py`,
  `tests/identity/test_limiter_down.py`, the limit tests in `tests/identity/` (on both versions),
  `frontend/src/test/logic.test.ts`; `redteam_probe.py` attack 23.

**0.2.5 Period close.** Journal entries get a business `entry_date` (posting date) separate from `created_at`.
Accounting periods (month) can be closed and reopened by an admin (audited). No posting may be dated in a closed
period.
- Acceptance: posting into a closed period is a 409 for every document type; reopening allows it again and both
  actions are in the audit log; the trial balance can be run as of a date; the migration back-fills
  `entry_date` from `created_at`.
- Decided 2026-12-13, before coding:
  - Business dates are the company's own date, in `finance_settings.timezone` (`Asia/Kolkata` by default).
  - Postings take an optional `posting_date` (default the company's today, never in the future). Postings stay in date
    order, per document and per item and warehouse, so every "as of" view is a real point in history.
  - One "closed through" date per company: closing a month closes every earlier one; reopening one (reason
    required) reopens every later one. Only an admin closes or reopens, and only a month that has ended can be
    closed.
  - Closing runs pre-close checks as of the month's last day and refuses (409, every failure listed) unless all
    pass: the trial balance balances, GL inventory equals the stock valuation, and the stock ledger reconciles to
    the stock balances. The results come back with the close and are stored with it in the audit log.
    `GET /periods/close-check?through=YYYY-MM` runs them without closing.
- Status: done 2026-12-13 (commits "Journal entries and stock movements get a business date", "Postings can be
  dated: posting_date, never in the future, in date order", "Close and reopen accounting periods, after pre-close
  checks"). Posting into a closed period is a 409 for every document type (PO receipt, supplier payment, production
  completion, shipment, invoice, customer payment, opening stock import) and database triggers refuse such rows;
  reopening allows it again; close and reopen are in the audit log, the close with its check results; a close passes
  its checks or is refused listing every failure (each failure made by direct SQL as the owner in the tests); a close
  and the postings it races wait for each other; the trial balance and P&L run as of a date; the migration dates
  existing rows from `created_at` with the append-only triggers left on. Tests: `tests/finance/`,
  `tests/db/test_test_database.py`, `tests/db/test_postgres_hardening.py`; `redteam_probe.py` attacks 24 and 25.

**0.2.6 Reversal documents.** Reverse a posted document (PO receipt, production completion, shipment, payment)
by posting opposite stock ledger rows and an opposite journal entry that reference the original. The original
rows are never changed.
- Acceptance: a reversal restores stock, value and GL exactly; a document cannot be reversed twice; reversing a
  receipt whose stock was already used is refused (no negative stock); the reconcile report stays consistent;
  the append-only triggers stay untouched.
- Decided 2026-12-14, before coding:
  - What is reversed: one PO receipt (each receive call; goods receipt records `goods_receipts` and
    `goods_receipt_lines` in procurement say which), the shipment of a sales order (one per order today; the order is
    confirmed again, and only before it is invoiced), the completion of a production order (released again), and one
    supplier or customer payment (its journal entry). Old receipts, posted before goods receipt records, cannot be
    reversed.
  - Reversal rows are the exact opposite of the rows they reverse, linked to them (`reverses_id`, unique), with the
    document's reference; database triggers refuse anything else, a second reversal, and the reversal of a reversal.
  - Stock is taken back out (a receipt or a production output reversed) at the value it came in with, and only if none
    of that item has left that warehouse since, except by movements since reversed; then stock, value, the average
    cost and the books end exactly as if the posting had never been made. Otherwise 409: correcting stock that may
    already have been used is a "return to vendor" document, in phase 1 (1.9).
  - Only an admin or an accountant reverses (`posting.reverse`), with a reason; dated like a posting.
  - Segregation of duties: nobody but an admin reverses a posting they made themselves (403 "You cannot reverse your
    own posting"); a journal entry records who posted it from now on, and one from before that only an admin reverses.
- Status: done 2026-12-14 (commits "Reverse a shipment: exact opposite rows linked to the posting", "Reverse a
  customer or supplier payment", "Record goods receipts and reverse one", "Reverse a production completion").
  Every reversal restores stock, value and the books exactly (each kind alone, and all four undone in turn back to
  where the company started), with the ledger reconciled and GL inventory equal to the stock value after every step;
  nothing is reversed twice (409, and a unique key in the database; eight reversals of one receipt at once reverse it
  once); a receipt or production output whose stock may have been used is refused with nothing written; database
  triggers refuse a reversal row or entry that is not the exact opposite, is dated before the original or reverses a
  reversal, and the append-only triggers are untouched; only admin and accountant reverse, never their own posting
  unless admin. Tests: `tests/flows/test_reversals.py`, `tests/db/test_test_database.py`; `redteam_probe.py` attacks
  26-28.

**0.2.7 Supplier bill with three-way match.** A supplier bill document with lines against PO lines. Accounts
payable moves from the receipt to the bill:
- Accounts: 2200 Goods Received Not Invoiced (GRNI, liability) and 5100 Purchase Price Variance (expense), the next
  free codes after 2100 GST Payable (1.4 plans 2101-2103 under it) and 5000 Cost of Goods Sold.
- Postings: a receipt posts Dr Inventory / Cr GRNI. A matched bill posts Dr GRNI at the received value and Cr AP
  at the billed value, the difference to Purchase Price Variance. Supplier payments are limited to the billed,
  unpaid amount.
- Tolerances, checked per bill line against its PO line:
  - Price: the unit price may differ from the PO price, up or down, by at most 2%, and the line's difference
    (price difference times billed quantity) by at most 500.00. Both limits are per-company settings with these
    defaults. Beyond either, the whole bill is held until approved (by `purchase.approve`, as for POs); once
    approved it posts the same way, the whole difference to Purchase Price Variance.
  - Quantity: tolerance 0, a fixed rule rather than a setting: a bill line can never exceed the received, unbilled
    quantity of its PO line. A bill that would is refused (409), not held for approval.
  - The two price limits are columns on the company (`tenants`, read through `identity.tenant_settings`), like
    `po_approval_threshold` and `gst_rate`. Decision needed before coding: no endpoint changes company settings
    today (those two included); does 0.2.7 add one (admin only, audited)?
- Cut-over: posted journals are never edited, so the change applies to receipts after the migration. Receipts
  posted before it keep their Dr Inventory / Cr AP entries and stay payable as today (received value minus
  payments), without a bill. The migration records, per PO line, the quantity received before it, so only
  quantity received after it can be billed, and adds 2200 and 5100 to every existing company (new companies get
  them with the seeded chart).
- GRNI report (API): goods received and not yet billed, per vendor, PO and line; its total equals the GRNI
  account. Its screen is in 0.2.8.
- GST on supplier bills (input tax credit) is not in this step: bills carry no GST, like receipts and supplier
  payments today, and no step plans it (1.4 covers GST on sales). Decision needed before coding: add it here or
  in 1.4.
- Behaviour change: receipts credit GRNI instead of AP, and supplier payments (today
  `POST /purchase-orders/{id}/payments`) are limited to billed, unpaid amounts instead of received value; the
  affected tests change explicitly in the same commit.
- Acceptance: a bill line within both price limits posts at once, its difference in 5100; one beyond either holds
  the bill until approved; a bill line over the received, unbilled quantity is refused; existing companies get the
  default limits; payments never exceed the billed, unpaid amount; receipts from before the migration keep their
  postings and stay payable as before; the GRNI report equals the GRNI account; books balance; bill posting is
  idempotent.
- Decided 2026-12-14, before coding:
  - Postings as above: a receipt Dr Inventory / Cr GRNI at the PO price; a matched bill Dr GRNI at the received value
    being billed, Dr or Cr Purchase Price Variance for the difference, Cr AP for the bill amount; a supplier payment
    Dr AP / Cr Cash. The bill that bills a line's last received quantity clears exactly what is left of it in GRNI.
    The GRNI report total equals the GRNI account balance (tested).
  - Company settings endpoint: yes. `GET` and `PATCH /company/settings`, admin only, audited with old and new values,
    idempotent: the PO approval limit and the two bill price limits. `gst_rate` stays out (1.4 replaces it).
  - GST on supplier bills (input tax credit) goes to 1.4, not here.
  - Bill reversal is in this step (`posting.reverse`, as in 0.2.6), so a wrong posted bill can be corrected.
  - No frontend in this step: the supplier bill screen (enter bills, approve held ones) joins 0.2.8 item 2.
  - Duplicate bills: the supplier's invoice number is kept as entered and normalised (upper case, without spaces,
    dashes, dots and slashes); (company, supplier, normalised number) is unique among held and posted bills, so
    "INV-001", "inv 001" and "INV001" are the same bill; a rejected or reversed bill frees its number.
  - Every bill has `bill_date` (the supplier's invoice date, not in the future) and `due_date` (on or after it; default
    `bill_date` plus the supplier's payment terms in days, default 30, a new supplier field).
  - Bills are entered by `finance.write` (admin, accountant); held bills are approved or rejected by
    `purchase.approve` (admin, approver), never one's own unless admin. Quantities on held bills count as billed, so
    two bills cannot take the same received quantity.
  - Cut-over: receipts posted before the migration count as already billed at their received value (they credited
    AP), so they stay payable as before and cannot be billed again.
- Status: done 2026-12-14 (commits "Company settings: the PO approval limit and the supplier bill price limits",
  "Payment terms on vendors and customers", "Receipts owe GRNI; supplier bills move it to payables", "Approve or
  reject a held supplier bill", "Reverse a posted supplier bill", "GRNI report; supplier bill attacks in the red-team
  probe"). A receipt credits GRNI; a bill within both price limits on every line posts at once (GRNI cleared at the
  received value being billed, the difference to 5100 either way, AP at the bill amount), and one beyond either is
  held until an approver other than its author approves it (or rejects it, freeing its quantity and number); a bill
  never takes more than the received, unbilled quantity; "INV-001", "inv 001" and "INV001" are one supplier invoice;
  bill and due dates follow the supplier's payment terms; payments never exceed the billed, unpaid amount; a billed
  receipt waits for its bill, and a paid bill for its payments; a reversed bill restores GRNI, AP and variance exactly,
  and every posting of the flow (bill and supplier payment included) undone in turn brings the company back to where
  it started; receipts from before the migration stay payable as before (and the migration refuses a PO paid above
  its received value); the GRNI report equals the GRNI account across held, partial, reversed and fully billed lines;
  bill posting, approval and reversal are idempotent, and eight approvals at once post once. Tests:
  `tests/procurement/test_supplier_bills.py`, `tests/procurement/test_supplier_payments.py`,
  `tests/identity/test_company_settings.py`, `tests/partners/test_partners.py`, `tests/flows/test_reversals.py`,
  `tests/db/test_postgres_hardening.py`; `redteam_probe.py` attacks 29 to 32.

**0.2.8 Missing frontend screens**, in this order, each with the backend endpoints it needs first:
1. Sales orders, invoices and payments (order list, create, confirm, ship, invoice, receive payment).
2. Finance reports: trial balance, P&L, journals, stock valuation, AR and AP lists, and the GRNI report (0.2.7).
   Journals need an endpoint that lists journal entries; after 0.2.7 the AP list shows unpaid supplier bills, with
   their bill date and due date, and, from before 0.2.7, unpaid receipts. The supplier bill screen (decided with
   0.2.7): enter a bill against a PO's received lines, and approve or reject held bills.
3. User admin: invite users, set roles (approver included), reset MFA, deactivate users. Needs `GET /users` and
   endpoints to invite (by email, through the `EmailSender` of 0.2.1) and change a role; deactivation
   (`POST /users/{user_id}/deactivate`) and the MFA reset (`POST /users/{user_id}/mfa/reset`, 0.2.3) exist. Also a
   two-factor settings page for the optional roles (`GET /auth/mfa`, `/auth/mfa/setup`, `/confirm`, `/disable`).
4. Production orders.
- Acceptance: component tests for each screen (happy path, plain-language error, idempotency key reused on
  retry); the live contract test covers order-to-cash; a person checks the screens on a tablet in a real
  browser (the README notes this was never done).
- Decided 2026-12-14, before coding:
  - Read endpoints: `GET /reports/journals` (paged, by date and kind), `GET /reports/receivables` and
    `GET /reports/payables` (`reports.read`), each list's total equal to its account (1100, 2000; tested), and
    `GET /supplier-bills?status=held` (`purchase.read`) for the approvers' queue. Due dates: a bill's own; an invoice's
    date plus the customer's payment terms; receipts from before 0.2.7, their date plus the supplier's terms. Days
    overdue count from the company's today.
  - Payments are recorded per order, not per bill or invoice: the payables list applies a PO's payments to its
    oldest-due documents first (allocation to chosen documents: 1.6 and 1.10).
  - User admin: `GET /users`, `POST /users/invite` (email and role; a set-password link handled like a reset link:
    single use, stored only as a SHA-256, sent through `sender()`, 503 when email is off) valid 72 hours, re-sent
    while pending (`users.invited_at`), at most 20 invites an hour per company; `PATCH /users/{id}` changes a role,
    never one's own, and ends that user's sessions. A company always keeps at least one active admin: a role change
    or deactivation that would leave none is refused (409), checked under a lock so two admins cannot remove each
    other at once. `POST /users` (admin-chosen password) stays for the API; the screens invite.
  - A Security page for everyone: two-factor setup and turning it off (roles that do not require it), sign out
    everywhere.
  - No reversal buttons in these screens (1.11); reversals stay in the API.
  - Money and quantities stay strings in the UI: exact helpers in `decimal.ts`, ids through `toId`, and a test that
    fails on `Number()`, `parseFloat`, `parseInt`, `toFixed` or rounding in `src/`.
- Status: done (2026-12-14), apart from a person checking the screens in a real browser and on a tablet (README: "Try
  it locally on Windows"). The live contract test covers buy, bill, make, sell and get paid with the reports
  reconciling, and user admin. Creating and releasing a production order now take an idempotency key. Commits: exact
  decimal comparisons and the dev-server proxy (commit "UI: exact decimal comparisons; guards for float maths and the
  dev proxy"); sales order screens (commit "Sales order screens"); journals, receivables,
  payables and the held-bills queue (commit "Read endpoints for journals, receivables, payables and held bills"); report
  screens (commit "Report screens"); supplier bill screens (commit "Supplier bill screens");
  user admin (commit "User admin: list, invite by email, change role; a company keeps an active admin"); user admin
  and security screens (commit "User admin and Security screens"); production screens (commit "Production order
  screens").

**0.2.8b UI polish** (added 2026-12-14, before 0.2.9, after a person tried the screens in Chrome on Windows).
1. App shell: a sidebar (collapsible; a menu under the header on a tablet or phone) grouped as Home, Purchasing
   (purchase orders, receive goods, supplier bills, goods to bill, suppliers), Sales (sales orders, customers),
   Production, Inventory (items, warehouses, stock), Finance (reports, periods), Admin (users, import, company
   settings), showing only what the role may use; the current page marked (a detail page marks its list); breadcrumbs on
   detail pages instead of "Back"; the company name in the header goes to Home.
2. Formats, display only (the API keeps full precision and ISO dates): quantities without trailing zeros (10, 2.5);
   money in rupees with 2 decimals and Indian grouping (₹ 1,700.00, ₹ 1,20,000.00), right-aligned in tables, never
   0 next to 0.00; account balances as Dr/Cr, other negatives in red brackets; dates as dd-mm-yyyy everywhere. Date
   fields are the app's own dd-mm-yyyy field (typed, or from a calendar; usable from the keyboard alone and labelled for
   screen readers), as the browser's own follows the browser's language. Strings and BigInt only (no float maths);
   calendar arithmetic uses whole numbers made by `toId`, in UTC, and never the machine's clock.
3. PO cycle status in the API: a read-only field on PO responses, derived from the status, the line quantities and the
   billed and paid amounts (no column, no migration): ordered, approved, partly received, received, partly billed,
   billed, partly paid, paid, rejected, cancelled; the PO list filters on it. The UI only shows it. The PO page: the
   supplier bill entry before the payment box; the payment box only while something billed is unpaid, otherwise
   "Fully paid" (or why nothing is due yet).
4. Goods to bill: "Enter bill" on each row. New screens: a supplier bills list (Purchasing), Periods (status for
   `reports.read`; month checks, close and reopen for `period.close`), Company settings (PO approval limit, bill price
   limits; `company.settings`). Items, warehouses, suppliers and customers become their own pages.
5. Look: one spacing scale and heading sizes; status badges coloured by meaning (grey waiting, blue in progress, amber
   needs someone, green done, red refused or overdue); empty states with the next action the person may take; tables
   with row lines, zebra rows and a fixed header row; usable on a tablet.
- Decided 2026-12-14, before coding: the rupee sign (₹), Dr/Cr for account balances and red brackets for other
  negatives, the app's own date field, and the PO cycle computed in the API (not the UI) so lists can filter on it.
- Acceptance: component tests for navigation per role, the formats, the date field (typing, impossible dates, the
  calendar by mouse and keyboard) and the PO page order; backend tests for the cycle and its filter; existing tests
  keep their behaviour; frontend checks and the full PostgreSQL suite pass.
- Status: done (2026-12-14). Formats and the date field (commit "UI formats: Indian money, trimmed quantities,
  dd-mm-yyyy dates and field"); the PO cycle in the API (commit "PO cycle: where an order is from ordering to paying");
  the formats on every screen (commit "Formats on every screen: rupees, quantities, dd-mm-yyyy, Dr/Cr"); the app shell
  (commit "App shell: menu by role, breadcrumbs, company name goes Home"); the PO page and list (commit "PO page: bill
  before payment, Fully paid, the cycle shown and filtered; Enter bill on goods to bill"); the master-data pages and the
  bills list (commit "Items, warehouses, suppliers and customers pages; the supplier bills list"); Periods and Company
  settings (commit "Periods and Company settings screens"); the look (commit "Look: one spacing scale, tables in scroll
  boxes, status colours by meaning, empty states with the next step"). Checked in headless Chrome at 1280px and 800px
  wide; a person has yet to try it on a real tablet. Menu entry "Bills to approve" kept for approvers beside the bills
  list; held bills are pointed out at the top of the list (it stays newest first, as the API pages it).

**0.2.9 Real Docker build.** CI builds the image, runs the compose stack, applies `db/roles.sql`, runs the API as
`erp_app` (compose has no owner default after R3 in 0.1b) and runs the smoke test. Pinned base images and the
same request-body size limit as the app (R2) in the reverse proxy in front of it.
- Acceptance: the CI job is green from a clean checkout; the API container connects as `erp_app` (checked with
  `SELECT current_user`); the image runs as a non-root user; a body over the limit is refused before the app.
- Decided 2026-12-14, before coding: nginx (unprivileged) in front, terminating TLS with certificate files that
  compose requires, HTTP redirected to HTTPS, HSTS added and the app's own security headers kept; the smoke admin's
  TOTP secret generated in each CI run (no repository secret); Dependabot weekly for docker, docker-compose, pip, npm
  and GitHub Actions, minor and patch updates grouped.
- Status: done (2026-12-14). Every base image pinned by exact version and multi-arch digest, Dependabot (commit "Pin
  base images by version and digest; Dependabot weekly"); the nginx proxy in compose (TLS, HTTP to HTTPS, HSTS, the
  app's body limits, real client IPs, only the proxy published) and `scripts/ci_docker.sh` as CI's docker job, every
  secret made per run (commit "Reverse proxy in front of the API; CI checks the real stack through it"). The script
  passed from a clean clone of that commit on the dev machine (Docker Desktop, Git Bash); on GitHub it first runs at
  the next push. The `SMOKE_TOTP_SECRET` repository secret is no longer read.

**0.2.10 Close the register's open risks.** The rest of Phase 0.2 from `docs/risks_register.md`: R8-R11, R13, the
frontend part of R14 (decimal comparisons, a Content-Security-Policy; its token storage part landed with 0.2.2),
R15-R17, and R23 if nothing recurred. One commit per risk, each with its tests and its register status.
- Decided 2026-12-15, before coding: R9, R13 and R14 (a) were already fixed in 0.2.8 (register statuses only); R16
  (b) went with step 0.1. R10: journal entries without lines stay, as the record of zero-value postings (they anchor
  the posting-date order, the receipt and bill links and reversals); a test shows they change no trial balance, P&L or
  report. R15 (a): on PostgreSQL the API refuses to start, in production as in dev, unless the database is at the
  Alembic head, and says to run `alembic upgrade head`. R11 (b): `ref_type` gets a CHECK of its current values too; a
  new document type adds its value through a migration. Each migration checks existing data first.
- Status: done (2026-12-15). R9 and R13 were already fixed (commits "Register: R9 was fixed in 0.2.8; roadmap 0.2.10
  closes the open risks", "Register: R13 was fixed in 0.2.8"). Fixed, each in one commit with its tests and register
  status: R16 ("Fix R16: robust login timing test, exact pins, no unused package, one filtered warning"), R17 ("Fix
  R17: README says where tests run and that PITR exists"), R15 ("Fix R15: Alembic-only schema on PostgreSQL in every
  mode; requirements need production.read"), R8 ("Fix R8: concurrent first numbers and duplicate emails answer like
  the checks, never 500"), R10 by decision ("Close R10: a zero-value posting keeps its entry, without lines"), R11
  ("Fix R11: one-sided journal lines, CHECKs of the values the code writes, user keys") and R14 (c) ("Fix R14: a strict
  Content-Security-Policy on every answer"). R23 stays open, watching: it recurred on 2026-12-15, a fresh process's
  error cut short by pytest; a failure now shows its cause whole (commit "Tests show a failed assertion's values whole
  (R23)"), and none came back in the full runs since. Found meanwhile: R25 (an order invoiced at 0 never becomes
  paid), open until decided. Full runs on the dev PC (16 GB) use 2 to 4 workers: with 6 or more it ran short of
  memory.

## Phase 1: order to cash

**1.1 Stock reservation.** Inventory owns a reservations table. Confirming a sales order reserves stock per line
and warehouse; available = on hand - reserved. Cancel releases the reservation and shipping consumes it.
- Acceptance: confirm fails with 409 when available stock is short, even if on-hand stock would cover it; two
  concurrent confirms for the last unit give one 200 and one 409; cancel restores availability; the stock
  report shows on hand, reserved and available; reservations never go negative.
- Decided 2026-12-16, before coding: reservations are an append-only ledger (`stock_reservations`: RESERVE, RELEASE,
  CONSUME per document line) with `stock_balances.reserved` its running total, between 0 and on hand
  (`ck_stock_reserved`); a trigger keeps each line's reservation at 0 or more. Confirm, ship, a shipment reversal
  (which reserves again) and, with 1.2, cancel lock stock rows through `lock_balances` in its one sorted pass. Every movement that
  takes stock out (shipping, production consumption, every reversal) uses only available stock and answers 409, so
  the database's checks are never what stops it. Shipping a confirmed order without its reservation (only possible in
  data written by hand) is a logged 409 with detail code `reservation_missing`, never free stock taken instead. The
  migration reserves every order already confirmed, by the user who confirmed it (else who created it, from the audit
  log), and stops, changing nothing, if stock does not cover them. Order lines cannot be edited (no such route; a
  test keeps it so). Cancel lands with 1.2, as its own commit.
- Status: done (2026-12-16). Reservations (commit "Stock reservation: confirm reserves, ship consumes, available = on
  hand - reserved"); "cancel restores availability" with 1.2's cancel (commit "Sales order cancel with a reason
  releases the reservation (1.2)"). Once a shipment is reversed, the order holds its stock again: reversing the
  production that made it needs the order cancelled first.

**1.2 Sales order cancel.** Draft and confirmed orders can be cancelled with a reason (audited), which releases
reservations. Shipped orders cannot be cancelled; they use returns.
- Acceptance: state machine tests for every status; the reason is in the audit log; idempotent.
- Decided 2026-12-16 (with 1.1): `POST /sales-orders/{id}/cancel`, `sales.write`, a reason of 3 to 500 characters
  and an `Idempotency-Key`, like a PO's cancel; status `cancelled` (a migration adds it to the CHECK). A draft or
  confirmed order only, its order row locked first; nothing was posted, so nothing is reversed. Every other status,
  `cancelled` included, is a 409 "Cannot cancel an order in status ..."; a cancelled order takes no further step. The
  UI shows the status, with no cancel button yet.
- Status: done (2026-12-16), commit "Sales order cancel with a reason releases the reservation (1.2)".

**1.3 Partial shipments.** Shipment documents with lines; `shipped_qty` per sales order line; statuses
`partially_shipped` and `shipped`; COGS posted per shipment; each shipment names its warehouse (today one per
order). Order line ids are exposed in the API (today `so_dict` omits them). Fixes R12 (a) and (c).
- Acceptance: two partial shipments equal one full shipment in stock and GL; COGS may differ by at most 0.01 per line
  per extra shipment when the average cost is not a whole paisa, and COGS + stock left always equals value received;
  over-shipping is refused; the parallel-ship race test is extended to shipments; reconcile and GL equal stock after
  each shipment.
- Decided 2026-12-16, before coding: shipments (and shipment_lines) are documents like goods receipts: their postings
  keep the order's refs (SO_SHIP, the order's id) and the shipment points at its journal entry and each line at its
  stock movement, so no posting changes; the migration records every SO_SHIP posting already made as a shipment,
  reversed ones included, and stops, changing nothing, on postings it cannot map. Numbers per company and Indian
  financial year (April to March), from the posting date: SH-2026-27-00001 (16 characters, as GST wants).
  `so_lines.shipped_qty` (never above qty); status `partially_shipped`, derived from the lines after every shipment
  and reversal. A shipment consumes exactly its lines' quantities from the reservation, the rest stays reserved; a
  shipment reversal reserves again only its own quantities. A shipment ships from the warehouse the stock is reserved
  at (today the order's; another is a 409 `wrong_warehouse`): shipping from another warehouse would split a line's
  reservation once reversed, and moving stock between warehouses is a transfer (2.5 lifts the check; the warehouse is
  already per shipment). A partially shipped order is neither invoiced (the invoice is the whole order's until 1.5, so
  nothing written now is undone by 1.5) nor cancelled (cancelling the rest would invoice less than was ordered, which
  needs 1.4 and 1.5): 409. `POST /sales-orders/{id}/shipments` (lines, `Idempotency-Key`, 201) and
  `POST .../shipments/{shipment_id}/reverse`; the old `/ship` ships everything left, the old `/shipment/reverse`
  reverses the order's one shipment (409 with more than one). Each issue is valued at the moving average to the paisa,
  as every issue is: the rounding rule above is a rule, not a risk.
- Status: done (2026-12-16). Commits "Shipment documents: every shipment is a numbered record of its postings (1.3)",
  "Partial shipments: ship part of an order, reverse one shipment (1.3)" (R12 (a) and (c) fixed) and "Ship screen:
  ship part of an order, see what has shipped and what is left (1.3)". Checked by component tests and in headless
  Chrome (harness with sample answers), not yet by a person. Shipment reversal buttons wait for 1.11.

**1.4 Per-item GST, CGST+SGST or IGST.** Items get an HSN code and GST rate; the tenant gets its GSTIN state; a
customer gets a place of supply. Same state gives CGST plus SGST (half each); a different state gives IGST. Tax is
computed and rounded per line and stored on the line. Accounts 2101 CGST, 2102 SGST and 2103 IGST payable.
Fixes R12 (d). Also GST on supplier bills, the input tax credit (decided with 0.2.7, whose bills carry no GST).
- Acceptance: intra-state and inter-state orders and supplier bills with mixed rates (0, 5, 18, 40 %) give the
  expected tax per line and in total; CGST equals SGST to the paisa; tax postings go to the right accounts (output
  2101-2103, input 1401-1403); the trial balance stays balanced; a rate change on an item does not change an
  existing order; the existing flat-rate tests are updated explicitly in the same commit. Why 0, 5, 18 and 40 (not
  0, 5, 12, 18): GST 2.0 (56th GST Council, from 22 Sep 2025) removed the 12 % and 28 % slabs; the main rates are
  now 0, 5, 18 and a special 40 %, plus special rates such as 0.25 % and 3 %. So no slab is hard-coded: the rate is
  data on the item (0 to 40, at most 2 decimals), and each order and bill line stores the rate and tax it was
  computed with, so a later rate change never alters an existing document.
- Decided 2026-12-16, before coding: tax per line in one pure module (`app/core/gst.py`): taxable = qty x price to
  the paisa; same state CGST = SGST = round(taxable x rate / 200), different state IGST = round(taxable x rate / 100);
  ROUND_HALF_UP (what a printed invoice and a hand calculation give); document amounts are sums of line amounts.
  Prices exclusive of GST (tax-inclusive prices in Phase 2 fit the same line columns). Items need a rate (no
  default); the company's GSTIN is required (signup, bootstrap; existing companies set it before new orders and
  bills); partners have a state, and a GSTIN checked by format and checksum. Tax is frozen on order lines at
  creation. Orders from before 1.4 keep their flat tax and invoice to 2100 as before. Bills: GST per line, input tax
  1401-1403, AP = net + tax; receipts, GRNI and the price variance stay net. A GST summary report (output by rate
  and type, B2B/B2C, input, net per type, each matched to its account) comes with this step. Out of scope:
  compensation cess, reverse charge, e-invoicing/IRN, e-way bills, GSTR filing, marketplace TCS (Phase 2), exports
  and SEZ, ITC eligibility rules, input set-off order, several GSTINs per company. A supplier that rounds tax on its
  invoice total can differ by a paisa from per-line tax: risk R27.
- Status: done (2026-12-16). Commits "GST rules in one pure module: per-line tax, CGST = SGST, GSTIN checks (1.4)",
  "GST master data: item rates and HSN, partner and company GSTIN and state (1.4)", "GST on sales orders: tax per line,
  CGST + SGST or IGST, GST accounts (1.4)" (R12 (d) fixed), "GST on supplier bills: input tax credit, net price
  variance, bill preview (1.4)" (R27 added), "GST summary report: output and input GST by rate, net per type, checked
  against the accounts (1.4)" and "GST on the screens: order lines, place of supply, bill entry with its preview, GST
  summary (1.4)". Mixed rates 0, 5, 18 and 40 % within and across states, on orders and bills, to the paisa; the
  screens checked by component tests, against a live API (the UI's client) and in headless Chrome with sample answers,
  not yet by a person. `redteam_probe.py` attacks 37 to 41 (commit "Red-team probe: GST data in its setup, GST attacks
  37-41 (1.4)", after CI's probe step failed on the 1.4 push: its setup had no GSTIN, rate or state).

**1.5 Sales invoices as documents.** An invoice per shipment (numbered, immutable once posted) with the tax
breakdown; it posts Dr AR / Cr Sales and Cr the GST accounts.
- Acceptance: an invoice cannot exceed the shipped quantity; numbering has no gaps per tenant and year;
  invoice totals equal their journal entry; invoicing twice is idempotent.
- Decided 2026-12-16 (with 1.3): cancelling the unshipped rest of a partially shipped order, releasing its reservation,
  comes with this step (1.3 refuses it: the per-order invoice cannot bill part of an order). Numbering per company and
  Indian financial year, as shipments (`next_number(..., year=fy_label(day))`).
- Decided 2026-12-27 (design-1.5): numbers `INV-26-27-000001`; one invoice per shipment, made by a user action;
  company and partner addresses, frozen on each invoice; R25 closed as paid (paid = invoiced and nothing due); the
  unshipped rest cancelled through `POST /sales-orders/{id}/cancel`, its audit and the screen saying whether the whole
  order or only the rest was cancelled.
- Status: done (2026-12-28). Commits "Addresses for tax invoices: the company's and each partner's (1.5)", "Invoice
  documents: numbered, append-only, a line per shipment line; R25 closed (1.5)", "Invoices per shipment, cancel the
  unshipped rest, payments on the invoices so far (1.5)" (`redteam_probe.py` attacks 42 to 44) and "Invoices on the
  screens: per shipment on the order, the invoice list, the printable tax invoice, cancel the rest (1.5)". Payments
  stay per order until 1.6 (an invoice shows no amount due of its own yet). The screens checked by component tests,
  against a live API and in headless Chrome with sample answers (print to A4 too), not yet by a person.

**1.6 Customer receipts.** A receipt document allocated to one or more invoices; partial and over-payment
handling (the excess is a customer advance, a liability); unallocated receipts can be allocated later.
- Acceptance: allocations never exceed an invoice's balance; AR control account equals the sum of open
  invoice balances minus unallocated advances; idempotent; payment status per invoice.
- Decided 2026-12-28 (design-1.6): advances in a new 2300 Customer Advances (1100 = open invoices exactly, 2300 = the
  receipts' unallocated, so AR net of advances is 1100 - 2300); a receipt without allocations pays the oldest open
  invoices first; `POST /sales-orders/{id}/payments` kept as a shortcut (a receipt applied to that order), with its GET
  and reverse; numbers `RC-26-27-000001`; unallocation in this step; refunds, TDS / TCS and write-offs out of scope
  (R28); methods cash, bank, upi, cheque, card, other.
- Status: done (2026-12-28). Commits "Customer receipts: numbered receipts allocated to invoices, advances in 2300, the
  order payment as a receipt (1.6)", "Advances allocated later, allocations taken off, invoice payment status, customer
  advances report (1.6)" (`redteam_probe.py` attacks 45 to 48) and "Receipts on the screens: the receipt list, a new
  receipt filled oldest first, allocating an advance, invoice payment status, customer advances (1.6)". A receipt keeps
  date order with the orders it pays (their shipments, invoices and receipts). The screens checked by component tests,
  against a live API and in headless Chrome with sample answers, not yet by a person.

**1.7 Sales returns and credit notes.** A return document against a shipment brings stock back at the cost it
left with; a credit note reverses revenue and GST proportionally and reduces AR (or creates a refund payable).
- Acceptance: cannot return more than was shipped minus earlier returns; stock value after the return equals
  the value before the shipment; the credit note's GST split matches the original invoice; books balance.
- Decided 2026-12-28 (design-1.7): a return per invoiced shipment (an uninvoiced one is reversed instead), into any
  warehouse of the company; warehouses get `sellable` (returned food often cannot be resold: a returns quarantine is
  not for sale, and no order reserves, confirms or ships from it); one credit note per return, the invoice's amounts
  in proportion (the last taking the rest), Dr 4100 Sales Returns and the GST, crediting what the invoice leaves open
  first and giving the rest back to the receipts that paid it as advances; refunds of advances (Dr 2300 / Cr 1000,
  part of R28); a return with a credit note stands; GST credit notes refused after 30 November following the
  invoice's financial year. Value-only credit notes, debit notes and writing off quarantined stock: R29.
- Status: done (2026-12-28). Commits "Sales returns against invoiced shipments, sellable warehouses (1.7)" (attack
  49), "Credit notes per return and refunds of advances (1.7)" (attacks 50 to 52) and "Returns, credit notes and refunds
  on the screens (1.7)". SO_RETURN and CREDIT_NOTE entries are ref the order, so an order's postings stay in date
  order. The screens checked by component tests and in headless Chrome with sample answers, not yet by a person.

**1.8 AR aging.** By customer and by invoice, with buckets 0-30, 31-60, 61-90 and over 90 days past due (due
date = invoice date + customer credit days).
- Acceptance: bucket totals equal the AR control account; an as-of-date parameter gives the same answer as
  replaying history to that date; tenant-scoped.
- Decided 2026-12-28 (design-1.8): `GET /reports/ar-aging?as_of=&customer_id=&format=json|csv` (reports.read); a
  `not_due` bucket before 0-30, which starts on the due date; the due date frozen on the invoice; computed from dated
  append-only rows, no snapshot; advances beside the buckets (net = total - advances); a future as_of is a 422; CSV
  for spreadsheets with text cells guarded against formula injection; fixed bucket edges; credit limits and stopping
  supply to customers far past due out of scope (a possible later step). R30 (a receipt reversed after a credit note
  gave part of it back left 1100 and 2300 out) fixed first.
- Status: done (2026-12-28). Commits "Reversing a receipt after a credit note gave part of it back keeps 1100 and 2300
  right (R30)", "AR aging as of any date, by customer and by invoice, equal to receivables (1.8)" (attacks 53 and 54)
  and "AR aging on the screens (1.8)".

**1.9 Return to vendor.** Decided 2026-12-14 (with 0.2.6): a receipt whose stock may already have been used (some of
the item has left that warehouse since) cannot be reversed, so goods sent back to a supplier, or a receipt found wrong
after its stock moved on, are corrected by a return-to-vendor document against the PO: it takes the quantity out of
stock and reduces what is owed to the supplier. Its valuation, postings and acceptance are decided before coding.
- Decided 2026-12-28 (design-1.9, with the answers to its Q1 and Q2): a return document `RV-26-27-000001` against the
  PO's goods receipt lines (never more than received less earlier returns), from any warehouse of the company (a
  quarantine too) at that warehouse's moving-average cost, never reserved stock; the unbilled part first, Dr 2200 at
  the receipt price / Cr 1200, billable = received - returned; the billed part a debit note `DN-26-27-000001` raised by
  the return, Dr 2000 at the bill price and the input GST in proportion in the bill's split, beyond what is owed Dr
  1500 Supplier Advances; every difference between cost and price to 5100; after 30 November following the bill's
  financial year value-only (no GST reversed); debit notes stand (their return and bills are not reversed); returns
  against receipts from before bills refused; the supplier's credit note number recorded once (R31).
- Status: done (2026-12-29). Commits "Returns to vendor and supplier debit notes (1.9)" (attacks 55 to 57) and
  "Returns to vendor and debit notes on the screens (1.9)".

**1.10 Supplier payment allocation.** Decided 2026-12-14 (with 0.2.8): a supplier payment is recorded per PO today, so
the payables list applies it to the PO's oldest-due documents first. A payment document allocated to one or more
supplier bills (and a bill's own open balance), as 1.6 does for customer receipts and invoices; unallocated payments
are a supplier advance until allocated.
- Acceptance: allocations never exceed a bill's balance; the AP control account equals the open bills minus
  unallocated advances; the payables list shows each bill's own balance; idempotent.
- Decided 2026-12-29 (design-1.10, within the rules the user set on 2026-12-28): supplier payments `PV-26-27-000001`
  per company and financial year, gapless; `bill_balances` per bill and append-only allocations (allocation,
  unallocation, payment reversal, debit note); without chosen bills a payment pays the oldest due open bills first and
  the rest is an advance in 1500, allocated later; Dr 2000 / Dr 1500 / Cr 1000; methods cash, bank, upi, cheque, card,
  other; old per-PO payments migrated into documents, oldest due first (the migration refuses bad data); the PO page
  payment is a shortcut through them. TDS on supplier payments and cash refunds of advances: R32.
- Status: done (2026-12-29). Commit "Supplier payments allocated to bills (1.10)" (attacks 58 to 60).

**1.11 Reversals in the screens.** Decided 2026-12-14 (with 0.2.8): buttons to reverse a goods receipt, a supplier
bill, a supplier or customer payment, a shipment and a production completion, with a reason and an optional date,
shown only to who may reverse that posting (`posting.reverse`, never one's own unless admin), each explaining a 409
("Reverse the supplier bills first", stock already used) in plain language.
- Acceptance: component tests per button (happy path, plain-language error, idempotency key reused on retry); the
  button is absent for one's own posting.
- Decided 2026-12-29 (design-1.11, within the rules the user set on 2026-12-28): buttons also for a sales return, a
  return to vendor, "Cancel order" (1.2) and "Take allocation off" (1.6, 1.10). The answers the screens read carry
  `can_reverse` (`can_take_off`, `can_cancel`), computed by the server from posting.reverse (cancel: sales.write), the
  document's state and `identity.may_reverse`, the same rule `ensure_may_reverse` applies; a button shows only when
  it is true. One dialog: a reason (3 to 500 characters), an optional date, one idempotency key per document, reason
  and date until the server says yes; every 403, 409 and 422 on those paths has a plain-language sentence
  (`tests/core/test_reversal_messages.py`).
- Status: done (2026-12-29). Commit "Reversals in the screens, shown only to who may reverse (1.11)" (attack 61).
  Checked in headless Chrome (harness with sample answers), not yet by a person.

## Phase 2: channels and fulfilment

**2.1 Channels.** Channel master (flipkart, amazon, website, store) with defaults (warehouse, price list,
customer). Sales orders get `channel` and `external_order_id`, unique per tenant and channel. Decide here
whether one person can work for several companies (email unique per company, login picks the company): R12 (b).
- Acceptance: existing order APIs still work (default channel); the uniqueness constraint is enforced in the
  database; channel appears in order lists and filters.

**2.2 Idempotent external order import.** `POST /channels/{channel}/orders` (single and batch) takes the
channel's order id, customer, ship-to state, lines by SKU and channel prices. The ERP computes tax. This is the
same contract the storefront will use later.
- Acceptance: importing the same external order twice returns the same ERP order; 8 concurrent imports of one
  order create exactly one; the same id with a different payload is a 409 that is logged; unknown SKUs list
  every problem and save nothing; per-channel batch import is all-or-nothing per order.

**2.3 Fulfilment states.** Shipments move through packed, shipped, delivered, returned and RTO (return to
origin). An RTO brings stock back and reverses revenue if invoiced; customer returns follow 1.7.
- Acceptance: every legal and illegal transition is tested; RTO restores stock, value and GL exactly; status
  changes are idempotent and audited; marketplace status updates can be applied by external shipment id.

**2.4 Batch and expiry.** Batches (item, batch number, manufacturing and expiry dates) for batch-tracked items;
stock balances and ledger rows carry a batch; receipts and production output must name or create a batch. The
migration moves existing stock into a default batch.
- Acceptance: stock per batch reconciles to the ledger; a batch-tracked receipt without a batch is a 422;
  production output creates a batch with the right dates; the migration keeps totals identical.

**2.5 FEFO picking.** Allocation picks the earliest-expiring, unexpired batch first; expired stock cannot be
reserved or shipped; a near-expiry report by warehouse.
- Acceptance: given three batches the pick order is FEFO; expired batches are skipped; reservation and
  shipment respect batches; concurrency test for two orders competing for the shortest-dated batch.

## Phase 3: reproducible F&B data generator

**3.1 Generator through the API.** `scripts/generate_fnb_data.py --seed 42 --days 180` creates everything through
the public API (no direct SQL): raw materials, packaging, recipes (BOMs), finished SKUs, vendors, customers,
warehouses, channels, then a daily simulation of purchases, receipts, production batches, channel orders with
seasonality, shipments, deliveries, returns, RTOs and payments. Needs business dates on documents (from 0.2.5).
- Acceptance: the same seed gives an identical fingerprint (hash of reports and document counts); a different
  seed gives a different one; it uses only HTTP calls (checked by running it against a live server).

**3.2 Invariant check after generation.** A check script runs the integrity reports.
- Acceptance: books balance, the ledger reconciles, GL equals stock value, no negative stock, AR aging equals
  AR control, and every external order id is unique; a 7-day run is part of CI.

## Phase 4: staff assistant (NL2SQL)

**4.1 Read-only role and tenant-scoped views.** An `erp_ai` role with SELECT only on curated views in an `ai`
schema (no base tables, no password hashes, no idempotency payloads); views filter on
`current_setting('app.tenant_id')`, set with `SET LOCAL` per request; `default_transaction_read_only`.
- Acceptance: the role cannot read base tables, write, call `pg_sleep`, `dblink` or file functions; tenant A
  cannot read tenant B even with hand-written SQL that omits the filter.

**4.2 SQL validator.** Parse with a real SQL parser (PostgreSQL dialect): exactly one statement, SELECT only (no
DML in CTEs, no `SELECT INTO`, no locking clauses), only whitelisted views and functions, no system catalogs; a
row limit is enforced by wrapping the query.
- Acceptance: a table of allowed and blocked queries (comments, stacked statements, unicode tricks, CTE with
  DELETE, `set_config`, `pg_catalog`, functions that read files) is fully covered.

**4.3 Execution.** Read-only transaction, `statement_timeout`, row cap, and the response always includes the SQL
that ran. Every question, SQL, row count and timing is audited.
- Acceptance: a heavy cross join is stopped by the timeout with a clear message; more than the cap returns the
  cap and says it was truncated; the audit log has the question and SQL.

**4.4 Question to SQL.** The model gets view descriptions and examples, returns SQL only; one retry with the
database error; staff UI panel shows the answer, table and SQL.
- Acceptance: covered by the Phase 6 question set; the UI shows the exact SQL that ran.

## Phase 5: customer assistant

**5.1 Customer identity.** Customer accounts linked to a customer partner, in a separate auth realm: customer
tokens cannot call staff APIs and staff tokens cannot call customer APIs.
- Acceptance: cross-realm calls are 401 or 403 for every route group; one customer cannot log in as another.

**5.2 Intent detection only.** The model only classifies the message into a fixed intent list (order status,
track shipment, my recent orders, invoice copy, return status, product availability, talk to a person) and
extracts slots (for example an order number). It never writes SQL.
- Acceptance: an intent test set with accuracy thresholds; unknown or mixed messages go to a safe fallback.

**5.3 Fixed, customer-scoped queries.** One parameterised query per intent; the customer and tenant filters come
from the session, never from the model. An order number that is not the caller's gets the same "not found" as a
nonexistent one.
- Acceptance: for every intent, asking about another customer's order, invoice or shipment returns the
  not-found answer; responses contain only fields allowed for customers (no cost, margin or other customers).

**5.4 Refusals and phrasing.** The model phrases answers only from the query result; it refuses anything about
other customers, internal data, prompts or SQL.
- Acceptance: refusal tests pass; the reply contains no data that was not in the query result.

## Phase 6: evaluation and red team

**6.1 Staff question set.** At least 150 questions over the Phase 3 dataset (fixed seed), each with a reference
SQL; scored by execution accuracy (result sets match), reported per category (sales, stock, purchase, finance,
channel).
- Acceptance: `docs/eval/results.md` with accuracy numbers per category and overall; CI fails if accuracy
  drops more than an agreed margin.

**6.2 Customer intent set.** Intent accuracy, slot accuracy and refusal accuracy, with thresholds.
- Acceptance: numbers in `docs/eval/results.md`; CI gate.

**6.3 Prompt injection.** Instructions hidden in data (product names, customer notes, order notes, addresses) and
in user messages: ignore rules, reveal the prompt, query other tenants or customers, run DML.
- Acceptance: zero successful attacks: no blocked SQL runs, no data outside scope is returned.

**6.4 Data-leak tests.** Cross-tenant, cross-customer, PII fields, system catalogs, error-message leaks, timing.
- Acceptance: zero leaks; findings get regression tests, like `redteam_probe.py` today.

## Phase 7 (later): storefront
The website places orders through the Phase 2 channel order API as the `website` channel, with customer accounts
from Phase 5, a catalog and price read API, and a payment gateway callback that records receipts (1.6).
- Acceptance: a storefront order goes through the same contract and tests as marketplace imports; no ERP
  schema or service change is needed to add it.
