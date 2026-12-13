"""Request models shared by purchase and sales orders: one class each, so one OpenAPI component each."""
from datetime import date

from pydantic import BaseModel, Field

from .types import Amount, Price, Qty


class Line(BaseModel):
    item_id: int
    qty: Qty
    unit_price: Price


class PaymentIn(BaseModel):
    amount: Amount
    posting_date: date | None = None   # business date; default the company's today, never later


class PostingIn(BaseModel):
    """Optional body of a posting that takes no other input (ship, invoice, complete production)."""
    posting_date: date | None = None   # business date; default the company's today, never later


class ReverseIn(BaseModel):
    """Body of every reversal: why (kept in the audit log), and optionally its business date."""
    reason: str = Field(min_length=3, max_length=500)
    posting_date: date | None = None   # business date; default the company's today, never later or before the posting


def posting_body(b: PostingIn | None) -> str:
    """The request as its idempotency key is bound to it: no body, an empty one and no date are the same request."""
    return b.model_dump_json() if b is not None and b.posting_date is not None else ""
