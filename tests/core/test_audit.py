"""Audit log."""
from tests.conftest import stock_up


def test_audit_log_records_actions(client, world):
    w = world
    stock_up(client, w)
    actions = {(a["entity"], a["action"]) for a in client.get("/reports/audit?limit=200", headers=w["h"]).json()}
    assert ("purchase_order", "approve") in actions and ("purchase_order", "receive") in actions
