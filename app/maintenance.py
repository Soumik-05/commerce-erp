"""Housekeeping:  python -m app.maintenance purge-idempotency [days]"""
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.core.db import SessionLocal
from app.core.idempotency import IdempotencyKey


def purge_idempotency(db, days: int = 7) -> int:
    """Idempotency keys only need to live as long as clients may retry."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    n = db.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff)).rowcount
    db.commit()
    return n


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "purge-idempotency":
        sys.exit(__doc__)
    with SessionLocal() as s:
        print(f"deleted {purge_idempotency(s, int(sys.argv[2]) if len(sys.argv) > 2 else 7)} keys")
