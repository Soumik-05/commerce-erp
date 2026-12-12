"""Router helpers: JSON-safe output, the Idempotency-Key header and paging parameters."""
from decimal import Decimal

from fastapi import Header, Query
from fastapi.encoders import jsonable_encoder


def out(obj):
    """JSON-safe (Decimals as strings, so money never passes through float)."""
    return jsonable_encoder(obj, custom_encoder={Decimal: str})


Idem = Header(default=None, alias="Idempotency-Key", max_length=100)
Page = dict(limit=Query(50, ge=1, le=200), offset=Query(0, ge=0))
