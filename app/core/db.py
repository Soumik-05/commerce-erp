from datetime import datetime, timezone

from sqlalchemy import JSON, ForeignKeyConstraint, Numeric, UniqueConstraint, create_engine, text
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


def tenant_unique(table):
    return UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id")


def utcnow():
    return datetime.now(timezone.utc)
