"""Request models shared by purchase and sales orders: one class each, so one OpenAPI component each."""
from pydantic import BaseModel

from .types import Amount, Price, Qty


class Line(BaseModel):
    item_id: int
    qty: Qty
    unit_price: Price


class PaymentIn(BaseModel):
    amount: Amount
