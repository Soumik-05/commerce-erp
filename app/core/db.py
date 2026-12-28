from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, CheckConstraint, ForeignKeyConstraint, Numeric, UniqueConstraint, create_engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str):
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()  # uncommitted work is rolled back on close


def unsafe_role(eng) -> str | None:
    """Why the role behind eng must not run the API, or None. The owner (or a superuser, or a member of the owner
    role) can disable the append-only triggers and is not bound by erp_app's limits (db/roles.sql). PostgreSQL only."""
    if eng.dialect.name != "postgresql":
        return None
    with eng.connect() as c:
        name, superuser, owner = c.execute(text(
            "SELECT current_user, r.rolsuper, EXISTS (SELECT 1 FROM pg_tables t WHERE t.schemaname = 'public'"
            " AND pg_has_role(current_user, t.tableowner, 'MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"
        )).one()
    if superuser:
        return f"database role {name!r} is a superuser"
    if owner:
        return f"database role {name!r} owns tables (or is a member of their owner)"
    return None


UPGRADE = "run `alembic upgrade head` as the database owner first"


def schema_problem(eng) -> str | None:
    """Why the database's schema is not the one this code was written for, or None. PostgreSQL only: its schema comes
    from Alembic alone (every trigger and constraint), so the API never builds or patches it (R15); SQLite, for quick
    local runs, is built with create_all."""
    if eng.dialect.name != "postgresql":
        return None
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    script = ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[2] / "alembic.ini")))
    heads = set(script.get_heads())
    with eng.connect() as c:
        if c.execute(text("SELECT to_regclass('alembic_version')")).scalar() is None:
            return f"the database has no Alembic revision; {UPGRADE}"
        current = set(c.execute(text("SELECT version_num FROM alembic_version")).scalars())
    if current == heads:
        return None
    if not current:
        return f"the database has no Alembic revision; {UPGRADE}"
    shown, needed = ", ".join(sorted(current)), ", ".join(sorted(heads))
    unknown = sorted(r for r in current if r not in {s.revision for s in script.walk_revisions()})
    if unknown:
        return (f"the database is at Alembic revision {shown}, which this code does not know (migrated by newer "
                "code?); run the code that matches the database")
    return f"the database is at Alembic revision {shown}, this code needs {needed}; {UPGRADE}"


# Column helpers for every models.py. All tables carry tenant_id. Quantities use 4 dp, money and stock value 2 dp.
Qty = Numeric(18, 4)
Money = Numeric(18, 2)
Value = Money  # stock value is kept at 2 dp so the GL and the stock ledger always agree


Json = JSON().with_variant(JSONB(), "postgresql")


def tfk(table, col, parent):
    """Composite FK (tenant_id, col) -> parent(tenant_id, id): the database itself refuses
    a row that points at another tenant's data."""
    return ForeignKeyConstraint(["tenant_id", col], [f"{parent}.tenant_id", f"{parent}.id"],
                                name=f"fk_{table}_{col}")


def one_of(table: str, column: str, values: tuple[str, ...]) -> CheckConstraint:
    """CHECK that column holds one of values, the ones the code writes, named ck_{table}_{column} (R11). A new value
    comes with a migration that replaces the CHECK."""
    listed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({listed})", name=f"ck_{table}_{column}")


def pg_check(sql: str, name: str) -> CheckConstraint:
    """A CHECK that only PostgreSQL builds: a regular expression (`~`), which SQLite (dev only, create_all) cannot
    parse, or arithmetic on Numeric columns (`total = net_total + tax_total`, `paid + credited <= invoiced`): exact on
    PostgreSQL's numeric, but SQLite keeps Numeric as binary floating point, where 33.33 + 1.66 is not 34.99, so it
    would refuse correct rows. The models still list it, so tests/db/test_schema_constraints.py compares it with the
    database."""
    return CheckConstraint(sql, name=name).ddl_if(dialect="postgresql")


def gst_state_check(table: str, column: str) -> CheckConstraint:
    """CHECK that column holds a GST state code a place of supply can have (app.core.gst.STATES), or NULL. A change
    to that list comes with a migration that replaces the CHECK."""
    from .gst import STATES
    listed = ", ".join(f"'{v}'" for v in STATES)
    return CheckConstraint(f"{column} IN ({listed})", name=f"ck_{table}_{column}")


def tenant_unique(table):
    return UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id")


def utcnow():
    return datetime.now(timezone.utc)
