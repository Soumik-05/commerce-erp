from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.schemas import Line


class SOIn(BaseModel):
    customer_id: int
    warehouse_id: int
    lines: list[Line] = Field(min_length=1, max_length=settings.max_lines)


def so_dict(so):
    return {"id": so.id, "number": so.number, "customer_id": so.customer_id, "status": so.status,
            "net_total": so.net_total, "tax_total": so.tax_total, "paid": so.paid,
            "lines": [{"item_id": l.item_id, "qty": l.qty, "unit_price": l.unit_price} for l in so.lines]}
