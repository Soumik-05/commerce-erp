"""Every stock movement works on rows locked first, in one pass sorted by (item, warehouse) (R7)."""
from decimal import Decimal

import pytest

from tests.conftest import stock_up


def test_stock_moves_only_on_rows_locked_by_lock_balances_in_one_sorted_pass(client, world):
    from app.core.context import Ctx
    from app.core.db import SessionLocal
    from app.modules.finance import service as finance
    from app.modules.identity import service as identity
    from app.modules.inventory import service as inventory
    w = world
    stock_up(client, w)
    assert w["steel"] < w["bolt"]
    with SessionLocal() as db:
        admin = identity.user_by_email(db, "admin@acme.com")
        ctx = Ctx(admin.id, admin.tenant_id, admin.role)
        one, today = Decimal("1"), finance.today(db, ctx.tenant_id)   # the company's date (R24), not the machine's
        with pytest.raises(RuntimeError, match="lock_balances"):
            inventory.issue(db, ctx, w["steel"], w["wh"], one, "SO_SHIP", 1, entry_date=today)       # not locked first
        inventory.lock_balances(db, ctx.tenant_id, issues=[(w["bolt"], w["wh"])])
        with pytest.raises(RuntimeError, match="one pass sorted"):
            inventory.lock_balances(db, ctx.tenant_id, issues=[(w["steel"], w["wh"])])   # would lock out of order
        inventory.lock_balances(db, ctx.tenant_id, issues=[(w["widget"], w["wh"])])   # no row yet, not created
        with pytest.raises(RuntimeError, match="in receipts"):
            inventory.receive(db, ctx, w["widget"], w["wh"], one, one, "PO_RECEIPT", 1, entry_date=today)
        assert inventory.issue(db, ctx, w["bolt"], w["wh"], one, "SO_SHIP", 1, entry_date=today).value == Decimal("1.00")
        db.rollback()                                                          # locks end with the transaction
        with pytest.raises(RuntimeError, match="lock_balances"):
            inventory.issue(db, ctx, w["bolt"], w["wh"], one, "SO_SHIP", 1, entry_date=today)
