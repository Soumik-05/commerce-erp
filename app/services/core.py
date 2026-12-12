"""Reference validation."""
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from ..models import Warehouse


def ensure_warehouse(db: Session, tenant_id: int, wh_id: int) -> None:
    wh = db.get(Warehouse, wh_id)
    if not wh or wh.tenant_id != tenant_id:
        raise DomainError(404, "Warehouse not found")

