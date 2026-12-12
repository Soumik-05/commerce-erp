"""Items (SKUs). Other modules check, read and add items only through these functions."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import create_audited
from app.core.context import Ctx
from app.core.errors import DomainError

from .models import Item


def create_item(db: Session, ctx: Ctx, fields: dict) -> Item | None:
    """None if the SKU already exists (the transaction is rolled back)."""
    return create_audited(db, ctx, Item(tenant_id=ctx.tenant_id, **fields), "item")


def list_items(db: Session, tenant_id: int):
    return db.scalars(select(Item).where(Item.tenant_id == tenant_id).order_by(Item.sku))


def get_item(db: Session, item_id: int) -> Item | None:
    """By id, any tenant: the caller checks item.tenant_id."""
    return db.get(Item, item_id)


def ensure_items(db: Session, tenant_id: int, ids) -> None:
    """Every referenced id must belong to THIS tenant (blocks cross-tenant references)."""
    ids = set(ids)
    found = set(db.scalars(select(Item.id).where(Item.tenant_id == tenant_id, Item.id.in_(ids))))
    if ids - found:
        raise DomainError(404, "Item not found", {"item_ids": sorted(ids - found)})


def items_by_ids(db: Session, tenant_id: int, ids) -> dict:
    """{id: item} for the ids that belong to this tenant."""
    return {i.id: i for i in db.scalars(select(Item).where(Item.tenant_id == tenant_id, Item.id.in_(ids)))}


def items_by_sku(db: Session, tenant_id: int) -> dict:
    return {i.sku: i for i in db.scalars(select(Item).where(Item.tenant_id == tenant_id))}


def add_item(db: Session, tenant_id: int, **fields) -> Item:
    """Adds without flushing: the caller flushes once (Excel import)."""
    item = Item(tenant_id=tenant_id, **fields)
    db.add(item)
    return item


def items_selectable(tenant_id: int):
    """SELECT id, sku, name, reorder_level FROM items WHERE tenant_id = ? ORDER BY sku: a base for reports that
    add columns from their own tables, joined with item_join()."""
    return select(Item.id, Item.sku, Item.name, Item.reorder_level).where(Item.tenant_id == tenant_id).order_by(Item.sku)


def item_join(item_id_col, tenant_id_col):
    """Join condition from another table's (tenant_id, item_id) columns to items."""
    return (item_id_col == Item.id) & (tenant_id_col == Item.tenant_id)
