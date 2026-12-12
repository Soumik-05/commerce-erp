"""Bounded input types: the API rejects values the database columns cannot hold (422, never 500)."""
from decimal import Decimal
from typing import Annotated

from pydantic import Field

Qty = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=4)]          # DB: Numeric(18,4)
QtyOrZero = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]
Price = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]        # DB: Numeric(18,2)
Amount = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=2)]
MAX_DOC_TOTAL = Decimal("9999999999999999.99")  # largest value Numeric(18,2) can hold
