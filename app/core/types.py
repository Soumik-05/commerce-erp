"""Bounded input types: the API rejects values the database columns cannot hold (422, never 500)."""
from decimal import Decimal
from typing import Annotated

from pydantic import Field

Qty = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=4)]          # DB: Numeric(18,4)
QtyOrZero = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]
Price = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]        # DB: Numeric(18,2)
Amount = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=2)]
# A GST rate (roadmap 1.4): a percentage from 0 to 40 with at most 2 decimals (GST 2.0's rates are 0, 5, 18 and 40,
# with special ones such as 0.25 and 3; no slab is hard-coded). DB: Numeric(5,2) with a CHECK of the same range.
GstRate = Annotated[Decimal, Field(ge=0, le=40, max_digits=4, decimal_places=2)]
HsnCode = Annotated[str, Field(pattern=r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$")]          # HSN or SAC: 4, 6 or 8 digits
StateCode = Annotated[str, Field(pattern=r"^[0-9]{2}$")]                                # a GST state code's shape
MAX_DOC_TOTAL = Decimal("9999999999999999.99")  # largest value Numeric(18,2) can hold
