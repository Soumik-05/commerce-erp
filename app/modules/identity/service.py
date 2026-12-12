"""Tenants, users, roles and permissions. Other modules check permissions with allowed() and read tenant
settings with tenant_settings(); nothing outside this module reads the tenants or users tables."""
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.context import Ctx
from app.core.security import hash_password
from app.modules.finance import service as finance

from .models import Tenant, User

PERMISSIONS = {
    "admin": {"*"},
    "purchaser": {"master.read", "purchase.write", "purchase.read", "inventory.read"},
    # decides on other people's POs (approve or reject); cannot create, receive or pay them
    "approver": {"master.read", "purchase.read", "purchase.approve"},
    "warehouse": {"master.read", "purchase.receive", "purchase.read", "inventory.read",
                  "production.write", "production.read"},
    "sales": {"master.read", "sales.write", "sales.read", "inventory.read"},
    "accountant": {"master.read", "finance.write", "reports.read", "inventory.read",
                   "purchase.read", "sales.read", "production.read"},
}


def allowed(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def role_names() -> list[str]:
    return sorted(PERMISSIONS)


def permissions_for(role: str) -> list[str]:
    """["*"] for a role that may do everything, else its permissions sorted."""
    perms = PERMISSIONS.get(role, set())
    return ["*"] if "*" in perms else sorted(perms)


@dataclass(frozen=True)
class TenantSettings:
    po_approval_threshold: Decimal
    gst_rate: Decimal


def tenant_settings(db: Session, tenant_id: int) -> TenantSettings:
    t = db.get(Tenant, tenant_id)
    return TenantSettings(t.po_approval_threshold, t.gst_rate)


def get_tenant(db: Session, tenant_id: int) -> Tenant | None:
    return db.get(Tenant, tenant_id)


def get_user(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def create_company(db: Session, company: str, email: str, password: str) -> tuple[Tenant, User]:
    """A new tenant with its chart of accounts and its first admin. The caller commits."""
    tenant = Tenant(name=company)
    db.add(tenant)
    db.flush()
    finance.seed_accounts(db, tenant.id)
    user = User(tenant_id=tenant.id, email=email, role="admin", password_hash=hash_password(password))
    db.add(user)
    return tenant, user


def create_user(db: Session, ctx: Ctx, email: str, role: str, password: str) -> User:
    user = User(tenant_id=ctx.tenant_id, email=email, role=role, password_hash=hash_password(password))
    db.add(user)
    db.flush()
    audit(db, ctx, "user", user.id, "create", {"role": role})
    return user


def deactivate_user(db: Session, ctx: Ctx, user: User) -> None:
    user.active = False  # takes effect immediately: the token's user is re-checked on every request
    audit(db, ctx, "user", user.id, "deactivate")
