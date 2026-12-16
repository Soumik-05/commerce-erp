"""Vendors and customers: their payment terms (roadmap 0.2.7: a supplier bill is due its bill date plus its
supplier's payment terms, unless the bill says otherwise)."""
import pytest


def partners(client, h):
    return {p["name"]: p for p in client.get("/partners", headers=h).json()}


def test_payment_terms_default_to_30_days(client, world):
    w = world
    assert {n: p["payment_terms_days"] for n, p in partners(client, w["h"]).items()} == {"SteelCo": 30, "BuyerCo": 30}
    r = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Slow Pay Ltd", "payment_terms_days": 90,
                                                       "state_code": "27"})
    assert r.status_code == 201, r.text
    assert partners(client, w["h"])["Slow Pay Ltd"] == {"id": r.json()["id"], "kind": "vendor", "name": "Slow Pay Ltd",
                                                        "gstin": None, "state_code": "27", "b2b": False,
                                                        "payment_terms_days": 90, "address": None}
    r = client.post("/partners", headers=w["h"], json={"kind": "vendor", "name": "Cash Co", "payment_terms_days": 0, "state_code": "27"})
    assert r.status_code == 201 and partners(client, w["h"])["Cash Co"]["payment_terms_days"] == 0


@pytest.mark.parametrize("days", [-1, 366, "x", 1.5, None])
def test_payment_terms_are_whole_days_up_to_a_year(client, world, days):
    r = client.post("/partners", headers=world["h"], json={"kind": "vendor", "name": "Odd Co", "payment_terms_days": days,
                                                          "state_code": "27"})
    assert r.status_code == 422
    assert "Odd Co" not in partners(client, world["h"])
