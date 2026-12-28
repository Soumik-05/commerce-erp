"""Module boundaries (CLAUDE.md "Architecture", docs/refactor_plan.md sections 1-3), enforced on every file in app/.

The rules are checked by reading the source (an AST scan): no app code runs, except to list the mapped tables.
- A module uses another module only through its service (`from app.modules.<other> import service as <other>`):
  never its models (tables), schemas or router.
- Core imports no module, except core.deps, which calls identity.service to load the user and check permissions.
- Only routers import core.deps (FastAPI dependencies): services, models and schemas never do.
- Routers run no SQL: no SQLAlchemy imports besides Session, no models, no db.execute/scalar/get/add/... calls.
- Textual SQL in a module (text(...), table(...)) names only that module's tables.
- Each table is declared in the models of the module that owns it (docs/refactor_plan.md section 3), so only
  finance can write journal entries and only inventory stock balances and the stock ledger.
"""
import ast
import re
from pathlib import Path

import pytest

from tests.conftest import ROOT

APP = ROOT / "app"
WIRING = {APP / "main.py", APP / "registry.py"}   # includes every router / imports every models.py
OWNERS = {  # docs/refactor_plan.md section 3
    "tenants": "identity", "users": "identity", "password_reset_tokens": "identity",
    "login_sessions": "identity", "refresh_tokens": "identity", "mfa_factors": "identity",
    "mfa_backup_codes": "identity", "items": "catalog", "partners": "partners",
    "warehouses": "inventory", "stock_balances": "inventory", "stock_ledger": "inventory",
    "stock_reservations": "inventory",
    "boms": "production", "bom_lines": "production", "production_orders": "production",
    "purchase_orders": "procurement", "po_lines": "procurement", "goods_receipts": "procurement",
    "goods_receipt_lines": "procurement", "supplier_bills": "procurement", "supplier_bill_lines": "procurement",
    "vendor_returns": "procurement", "vendor_return_lines": "procurement", "supplier_debit_notes": "procurement",
    "supplier_debit_note_lines": "procurement", "supplier_payments": "procurement", "bill_balances": "procurement",
    "supplier_payment_allocations": "procurement", "sales_orders": "sales", "so_lines": "sales",
    "shipments": "sales", "shipment_lines": "sales", "invoices": "sales", "invoice_lines": "sales",
    "customer_receipts": "sales", "receipt_allocations": "sales", "invoice_balances": "sales",
    "sales_returns": "sales", "sales_return_lines": "sales", "credit_notes": "sales", "credit_note_lines": "sales",
    "customer_refunds": "sales",
    "accounts": "finance", "journal_entries": "finance", "journal_lines": "finance", "finance_settings": "finance",
    "doc_counters": "core", "audit_log": "core", "idempotency_keys": "core", "email_outbox": "core",
}
SQL_CALLS = {"execute", "scalar", "scalars", "get", "add", "add_all", "query", "flush", "delete", "merge",
             "refresh", "exec_driver_sql"}
SQL_TABLE = re.compile(r"\b(?:from|join|into|update|table)\s+\"?([a-z_]+)", re.I)


def dotted(path: Path) -> list[str]:
    """app/modules/sales/service.py -> [app, modules, sales, service]"""
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return parts[:-1] if parts[-1] == "__init__" else parts


def imports(path: Path, tree: ast.AST) -> list[tuple[int, str]]:
    """(line, target) for every import, relative ones resolved. `from a import b` gives a.b (b: a module or a name)."""
    package = dotted(path) if path.name == "__init__.py" else dotted(path)[:-1]
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [(n.lineno, a.name) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                base = ".".join(package[:len(package) - n.level + 1] + ([base] if base else []))
            out += [(n.lineno, f"{base}.{a.name}") for a in n.names]
    return out


def mapped_classes() -> set[str]:
    from app import registry  # noqa: F401  (every models.py)
    from app.core.db import Base
    return {m.class_.__name__ for m in Base.registry.mappers}


def violations(path: Path, source: str, models: set[str]) -> list[tuple[str, str]]:
    """(rule, message) for every broken rule in one file; `models` are the mapped class names."""
    tree = ast.parse(source)
    parts = dotted(path)
    where = f"{path.relative_to(ROOT).as_posix()}"
    module = parts[2] if parts[:2] == ["app", "modules"] and len(parts) > 2 else None
    in_core = parts[:2] == ["app", "core"]
    is_router = path.name == "router.py" and (module or in_core)
    out = []
    for line, target in imports(path, tree):
        t = target.split(".")
        if t[:2] == ["app", "modules"] and len(t) > 2 and path not in WIRING:
            other = t[2]
            if in_core:
                if not (path == APP / "core" / "deps.py" and t[2:4] == ["identity", "service"]):
                    out.append(("core", f"{where}:{line} core imports module code: {target}"))
            elif other != module and t[3:4] != ["service"]:
                out.append(("modules", f"{where}:{line} uses {other} other than through its service: {target}"))
        if target.startswith("app.core.deps") and not is_router:
            out.append(("deps", f"{where}:{line} imports core.deps but is not a router: {target}"))
        if is_router:
            if t[0] == "sqlalchemy" and target != "sqlalchemy.orm.Session":
                out.append(("router-sql", f"{where}:{line} router imports {target}"))
            if t[-1] in models or (module and t[:4] == ["app", "modules", module, "models"]):
                out.append(("router-sql", f"{where}:{line} router imports a model: {target}"))
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute | ast.Name)):
            continue
        name = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id
        if is_router and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                and n.func.value.id == "db" and name in SQL_CALLS:
            out.append(("router-sql", f"{where}:{n.lineno} router runs SQL: db.{name}(...)"))
        if module and name in ("text", "table", "exec_driver_sql"):
            for arg in n.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    for table in SQL_TABLE.findall(arg.value):
                        if OWNERS.get(table.lower(), module) != module:
                            out.append(("sql-tables", f"{where}:{n.lineno} SQL on {table}, owned by "
                                                      f"{OWNERS[table.lower()]}"))
    return out


@pytest.fixture(scope="module")
def found():
    models = mapped_classes()
    out = []
    for path in sorted(APP.rglob("*.py")):
        out += violations(path, path.read_text(encoding="utf-8"), models)
    return out


@pytest.mark.parametrize("rule", ["modules", "core", "deps", "router-sql", "sql-tables"])
def test_app_keeps_the_module_boundaries(found, rule):
    assert [m for r, m in found if r == rule] == []


def test_each_table_is_declared_by_its_owner():
    from app import registry  # noqa: F401
    from app.core.db import Base
    declared = {}
    for m in Base.registry.mappers:
        mod = m.class_.__module__.split(".")
        declared[m.local_table.name] = "core" if mod[:2] == ["app", "core"] else (
            mod[2] if mod[:2] == ["app", "modules"] and mod[3:] == ["models"] else m.class_.__module__)
    assert declared == OWNERS


BAD = [  # (file, source, rule): the checker must catch each of these
    ("modules/sales/service.py", "from app.modules.inventory.models import StockLedger", "modules"),
    ("modules/sales/service.py", "from ..inventory import models", "modules"),
    ("modules/sales/service.py", "from app.modules.finance.schemas import X", "modules"),
    ("modules/imports/service.py", "import app.modules.catalog.models", "modules"),
    ("core/audit.py", "from app.modules.finance import service as finance", "core"),
    ("modules/sales/service.py", "from app.core.deps import require", "deps"),
    ("modules/sales/router.py", "from sqlalchemy import select", "router-sql"),
    ("modules/sales/router.py", "from .models import SalesOrder", "router-sql"),
    ("modules/sales/router.py", "def f(db):\n    return db.scalars(q)", "router-sql"),
    ("modules/sales/service.py", "def f(db):\n    db.execute(text('UPDATE stock_balances SET qty = 0'))", "sql-tables"),
]
GOOD = [  # and must accept these
    ("modules/sales/service.py", "from app.modules.inventory import service as inventory"),
    ("modules/sales/service.py", "from .models import SalesOrder, SOLine"),
    ("modules/sales/router.py", "from . import service as sales\nfrom sqlalchemy.orm import Session"),
    ("modules/sales/router.py", "def f(db):\n    db.commit()"),
    ("core/deps.py", "from app.modules.identity import service as identity"),
    ("modules/sales/service.py", "def f(db):\n    db.execute(text('SELECT 1 FROM sales_orders'))"),
]


@pytest.mark.parametrize("file,source,rule", BAD, ids=[f"{f}:{r}" for f, _, r in BAD])
def test_checker_catches_violations(file, source, rule):
    assert [r for r, _ in violations(APP / file, source, {"SalesOrder", "StockLedger"})] == [rule]


@pytest.mark.parametrize("file,source", GOOD, ids=[f for f, _ in GOOD])
def test_checker_accepts_allowed_code(file, source):
    assert violations(APP / file, source, {"SalesOrder", "StockLedger"}) == []
