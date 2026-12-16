"""Company settings (roadmap 0.2.7): the PO approval limit and the supplier bill price limits, read and changed by an
admin only, every change audited with its old and new values."""
import pytest

from tests.conftest import COMPANY_GSTIN, signup, user

DEFAULTS = {"po_approval_threshold": "100000.00", "bill_price_tolerance_pct": "2.00",
            "bill_price_tolerance_amount": "500.00", "gstin": COMPANY_GSTIN, "gst_state_code": "27",   # GSTIN: 1.4
            "address": None}                                                                      # address: 1.5


def settings(client, h):
    r = client.get("/company/settings", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def change(client, h, **body):
    return client.patch("/company/settings", headers=h, json=body)


def test_every_company_starts_with_the_default_limits(client, world):
    assert settings(client, world["h"]) == DEFAULTS
    assert settings(client, signup(client, "Other Co", "boss@other.com")) == DEFAULTS


def test_an_admin_changes_a_limit_audited_and_only_for_their_company(client, world):
    w = world
    other = signup(client, "Other Co", "boss@other.com")
    r = change(client, w["h"], bill_price_tolerance_pct="5", bill_price_tolerance_amount="250.5")
    assert r.status_code == 200, r.text
    assert r.json() == settings(client, w["h"]) == {**DEFAULTS, "bill_price_tolerance_pct": "5.00",
                                                    "bill_price_tolerance_amount": "250.50"}
    assert settings(client, other) == DEFAULTS
    [entry] = [a for a in client.get("/reports/audit", headers=w["h"]).json() if a["action"] == "settings"]
    assert (entry["entity"], entry["detail"]) == ("company", {"changes": {
        "bill_price_tolerance_pct": {"from": "2.00", "to": "5.00"},
        "bill_price_tolerance_amount": {"from": "500.00", "to": "250.50"}}})
    assert change(client, w["h"], bill_price_tolerance_pct="5.00").status_code == 200    # no change: not audited
    assert len([a for a in client.get("/reports/audit", headers=w["h"]).json() if a["action"] == "settings"]) == 1


def test_the_po_approval_limit_takes_effect(client, world):
    w = world
    approver = user(client, w, "ap@acme.com", "approver")
    buyer = user(client, w, "buyer@acme.com", "purchaser")
    po = client.post("/purchase-orders", headers=buyer, json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "10", "unit_price": "10"}]}).json()          # 100.00
    assert change(client, w["h"], po_approval_threshold="99.99").status_code == 200
    r = client.post(f"/purchase-orders/{po['id']}/approve", headers=approver)
    assert r.status_code == 403 and "Approval limit exceeded" in r.json()["error"]
    assert change(client, w["h"], po_approval_threshold="100").status_code == 200
    assert client.post(f"/purchase-orders/{po['id']}/approve", headers=approver).status_code == 200


@pytest.mark.parametrize("role", ["accountant", "approver", "purchaser", "warehouse", "sales"])
def test_only_an_admin_reads_or_changes_the_settings(client, world, role):
    h = user(client, world, f"{role}@acme.com", role)
    assert client.get("/company/settings", headers=h).status_code == 403
    assert change(client, h, bill_price_tolerance_pct="50").status_code == 403
    assert settings(client, world["h"]) == DEFAULTS


@pytest.mark.parametrize("body", [
    {}, {"gst_rate": "5"}, {"bill_price_tolerance_pct": None}, {"bill_price_tolerance_pct": "-0.01"},
    {"bill_price_tolerance_pct": "100.01"}, {"bill_price_tolerance_pct": "2.001"}, {"bill_price_tolerance_pct": "x"},
    {"bill_price_tolerance_amount": "-1"}, {"bill_price_tolerance_amount": "1e20"}, {"po_approval_threshold": "-5"},
    {"po_approval_threshold": "0.001"}, {"po_approval_threshold": "1" * 17}])
def test_settings_out_of_bounds_are_refused(client, world, body):
    assert change(client, world["h"], **body).status_code == 422
    assert settings(client, world["h"]) == DEFAULTS


def test_the_limits_can_be_zero_or_a_hundred_percent(client, world):
    assert change(client, world["h"], bill_price_tolerance_pct="0", bill_price_tolerance_amount="0",
                  po_approval_threshold="0").json() == {**DEFAULTS, "po_approval_threshold": "0.00",
                                                       "bill_price_tolerance_pct": "0.00", "bill_price_tolerance_amount": "0.00"}
    assert change(client, world["h"], bill_price_tolerance_pct="100").json()["bill_price_tolerance_pct"] == "100.00"


def test_a_settings_change_is_idempotent(client, world):
    h = {**world["h"], "Idempotency-Key": "settings-1"}
    a = client.patch("/company/settings", headers=h, json={"bill_price_tolerance_pct": "3"})
    b = client.patch("/company/settings", headers=h, json={"bill_price_tolerance_pct": "3"})
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert client.patch("/company/settings", headers=h, json={"bill_price_tolerance_pct": "4"}).status_code == 422
    assert settings(client, world["h"])["bill_price_tolerance_pct"] == "3.00"
