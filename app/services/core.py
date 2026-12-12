"""Reference validation."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from ..models import Item, Warehouse


def ensure_items(db: Session, tenant_id: int, ids) -> None:
    """Every referenced id must belong to THIS tenant (blocks cross-tenant references)."""
    ids = set(ids)
    found = set(db.scalars(select(Item.id).where(Item.tenant_id == tenant_id, Item.id.in_(ids))))
    if ids - found:
        raise DomainError(404, "Item not found", {"item_ids": sorted(ids - found)})


def ensure_warehouse(db: Session, tenant_id: int, wh_id: int) -> None:
    wh = db.get(Warehouse, wh_id)
    if not wh or wh.tenant_id != tenant_id:
        raise DomainError(404, "Warehouse not found")

