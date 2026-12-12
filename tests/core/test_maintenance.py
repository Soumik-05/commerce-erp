from datetime import datetime, timedelta, timezone

from app.core.db import SessionLocal
from app.core.idempotency import IdempotencyKey
from app.maintenance import purge_idempotency


def test_purge_removes_only_old_idempotency_keys(client):
    old = datetime.now(timezone.utc) - timedelta(days=30)
    with SessionLocal() as db:
        db.add_all([IdempotencyKey(tenant_id=1, scope="s", key="old", user_id=1, request_hash="h", response={}, created_at=old),
                    IdempotencyKey(tenant_id=1, scope="s", key="new", user_id=1, request_hash="h", response={})])
        db.commit()
        assert purge_idempotency(db, days=7) == 1
        assert [k.key for k in db.query(IdempotencyKey)] == ["new"]
