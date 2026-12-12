"""hardening: tenant-safe keys, indexes, immutability and balance triggers

PostgreSQL only. Fails (and rolls back) if existing data already violates a rule, e.g. a row that
points at another tenant's item. Fix the data, then re-run.
"""
import sqlalchemy as sa
from alembic import op

revision = "f03060c05a2e"
down_revision = "9e9e026221c7"
branch_labels = None
depends_on = None

# (child table, column, parent table)
REFS = [
    ("stock_balances", "item_id", "items"), ("stock_balances", "warehouse_id", "warehouses"),
    ("stock_ledger", "item_id", "items"), ("stock_ledger", "warehouse_id", "warehouses"),
    ("boms", "item_id", "items"),
    ("bom_lines", "bom_id", "boms"), ("bom_lines", "component_id", "items"),
    ("purchase_orders", "vendor_id", "partners"),
    ("po_lines", "po_id", "purchase_orders"), ("po_lines", "item_id", "items"),
    ("sales_orders", "customer_id", "partners"), ("sales_orders", "warehouse_id", "warehouses"),
    ("so_lines", "so_id", "sales_orders"), ("so_lines", "item_id", "items"),
    ("production_orders", "item_id", "items"), ("production_orders", "warehouse_id", "warehouses"),
    ("journal_lines", "entry_id", "journal_entries"), ("journal_lines", "account_id", "accounts"),
]
TENANT_UNIQUE = ["items", "partners", "warehouses", "boms", "purchase_orders", "sales_orders",
                 "accounts", "journal_entries"]
LINE_TABLES = [("po_lines", "purchase_orders", "po_id"), ("so_lines", "sales_orders", "so_id"),
               ("bom_lines", "boms", "bom_id"), ("journal_lines", "journal_entries", "entry_id")]
INDEXES = [
    ("ix_partners_tenant_kind", "partners", ["tenant_id", "kind"]),
    ("ix_bom_lines_bom", "bom_lines", ["bom_id"]),
    ("ix_ledger_ref", "stock_ledger", ["tenant_id", "ref_type", "ref_id"]),
    ("ix_po_tenant_status", "purchase_orders", ["tenant_id", "status"]),
    ("ix_po_vendor_approved", "purchase_orders", ["tenant_id", "vendor_id", "approved_at"]),
    ("ix_po_lines_po", "po_lines", ["po_id"]),
    ("ix_mo_tenant_status", "production_orders", ["tenant_id", "status"]),
    ("ix_so_tenant_status", "sales_orders", ["tenant_id", "status"]),
    ("ix_so_lines_so", "so_lines", ["so_id"]),
    ("ix_journal_ref", "journal_entries", ["tenant_id", "ref_type", "ref_id"]),
    ("ix_journal_lines_entry", "journal_lines", ["entry_id"]),
    ("ix_journal_lines_account", "journal_lines", ["account_id"]),
    ("ix_audit_entity", "audit_log", ["tenant_id", "entity", "entity_id"]),
]
APPEND_ONLY = ["stock_ledger", "journal_entries", "journal_lines", "audit_log"]

FORBID_FN = """
CREATE FUNCTION erp_forbid_change() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION '% on % is not allowed: this table is append-only', TG_OP, TG_TABLE_NAME
    USING ERRCODE = '42501';
END; $$ LANGUAGE plpgsql;
"""
BALANCE_FN = """
CREATE FUNCTION erp_check_journal_balanced() RETURNS trigger AS $$
DECLARE d numeric; c numeric;
BEGIN
  SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0) INTO d, c
    FROM journal_lines WHERE entry_id = NEW.entry_id;
  IF d <> c THEN
    RAISE EXCEPTION 'Journal entry % is unbalanced: debit % <> credit %', NEW.entry_id, d, c;
  END IF;
  RETURN NULL;
END; $$ LANGUAGE plpgsql;
"""


def _drop_single_fk(table, col):
    for fk in sa.inspect(op.get_bind()).get_foreign_keys(table):
        if fk["constrained_columns"] == [col]:
            op.drop_constraint(fk["name"], table, type_="foreignkey")


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        raise RuntimeError("This migration requires PostgreSQL")

    for t in ("purchase_orders", "sales_orders", "production_orders", "idempotency_keys"):
        op.add_column(t, sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                                   server_default=sa.func.now()))
    op.create_index("ix_idempotency_keys_created_at", "idempotency_keys", ["created_at"])

    for table, parent, fk in LINE_TABLES:  # lines carry tenant_id so the DB can check consistency
        op.add_column(table, sa.Column("tenant_id", sa.Integer(), nullable=True))
        op.execute(f"UPDATE {table} t SET tenant_id = p.tenant_id FROM {parent} p WHERE p.id = t.{fk}")
        op.alter_column(table, "tenant_id", nullable=False)

    for table, col, _ in REFS:
        _drop_single_fk(table, col)
    for t in TENANT_UNIQUE:
        op.create_unique_constraint(f"uq_{t}_tenant_id", t, ["tenant_id", "id"])
    for table, col, parent in REFS:
        op.create_foreign_key(f"fk_{table}_{col}", table, parent, ["tenant_id", col], ["tenant_id", "id"])

    for name, table, cols in INDEXES:
        op.create_index(name, table, cols)

    op.execute("ALTER TABLE audit_log ALTER COLUMN detail TYPE jsonb USING detail::jsonb")
    op.execute("ALTER TABLE idempotency_keys ALTER COLUMN response TYPE jsonb USING response::jsonb")

    op.execute(FORBID_FN)
    for t in APPEND_ONLY:
        op.execute(f"CREATE TRIGGER trg_append_only_{t} BEFORE UPDATE OR DELETE ON {t} "
                   f"FOR EACH ROW EXECUTE FUNCTION erp_forbid_change()")
        op.execute(f"CREATE TRIGGER trg_no_truncate_{t} BEFORE TRUNCATE ON {t} "
                   f"FOR EACH STATEMENT EXECUTE FUNCTION erp_forbid_change()")
    op.execute(BALANCE_FN)
    op.execute("CREATE CONSTRAINT TRIGGER trg_journal_balanced AFTER INSERT ON journal_lines "
               "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erp_check_journal_balanced()")


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_journal_balanced ON journal_lines")
    op.execute("DROP FUNCTION IF EXISTS erp_check_journal_balanced()")
    for t in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS trg_append_only_{t} ON {t}")
        op.execute(f"DROP TRIGGER IF EXISTS trg_no_truncate_{t} ON {t}")
    op.execute("DROP FUNCTION IF EXISTS erp_forbid_change()")

    op.execute("ALTER TABLE idempotency_keys ALTER COLUMN response TYPE json USING response::json")
    op.execute("ALTER TABLE audit_log ALTER COLUMN detail TYPE json USING detail::json")
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)

    for table, col, _ in REFS:
        op.drop_constraint(f"fk_{table}_{col}", table, type_="foreignkey")
    for t in TENANT_UNIQUE:
        op.drop_constraint(f"uq_{t}_tenant_id", t, type_="unique")
    for table, col, parent in REFS:
        op.create_foreign_key(None, table, parent, [col], ["id"])

    for table, _, _ in LINE_TABLES:
        op.drop_column(table, "tenant_id")
    op.drop_index("ix_idempotency_keys_created_at", table_name="idempotency_keys")
    for t in ("purchase_orders", "sales_orders", "production_orders", "idempotency_keys"):
        op.drop_column(t, "created_at")
