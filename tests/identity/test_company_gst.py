"""The company's GST registration (roadmap 1.4): a new company gives its GSTIN at signup (and app.bootstrap), checked
by format and check character; its GST state comes from it. An admin reads and changes it in the company settings,
audited; it is never removed."""
import pytest

from tests.conftest import COMPANY_GSTIN, gstin, signup

KA = gstin("29")


def register(client, **body):
    return client.post("/auth/register-tenant", json={"company": "Spice Co", "email": "boss@spice.com",
                                                      "password": "supersecret1", **body})


def test_a_new_company_gives_its_gstin_and_its_state_comes_from_it(client):
    r = register(client, gstin=f" {KA.lower()} ")
    assert r.status_code == 201, r.text
    from tests.conftest import login
    got = client.get("/company/settings", headers=login(client, "boss@spice.com")).json()
    assert (got["gstin"], got["gst_state_code"]) == (KA, "29")


@pytest.mark.parametrize("body, status, error", [
    ({}, 422, None),
    ({"gstin": None}, 422, None),
    ({"gstin": ""}, 422, "A GSTIN has 15 characters"),
    ({"gstin": "27AAPFU0939F1ZW"}, 422, "This GSTIN's check character is wrong"),
    ({"gstin": "25AAPFU0939F1ZV"}, 422, "This GSTIN's state code is not valid"),
])
def test_signup_without_a_valid_gstin_is_refused_and_creates_nothing(client, body, status, error):
    r = register(client, **body)
    assert r.status_code == status, r.text
    if error:
        assert r.json()["error"] == error
    assert client.post("/auth/login", data={"username": "boss@spice.com", "password": "supersecret1"}).status_code == 401


def test_an_admin_changes_the_companys_gstin_audited_and_the_state_follows(client):
    h = signup(client)
    r = client.patch("/company/settings", headers=h, json={"gstin": KA})
    assert r.status_code == 200, r.text
    assert (r.json()["gstin"], r.json()["gst_state_code"]) == (KA, "29")
    [entry] = [a for a in client.get("/reports/audit", headers=h).json() if a["action"] == "settings"]
    assert entry["detail"] == {"changes": {"gstin": {"from": COMPANY_GSTIN, "to": KA},
                                           "gst_state_code": {"from": "27", "to": "29"}}}
    assert client.patch("/company/settings", headers=h, json={"gstin": KA.lower()}).status_code == 200   # no change
    assert len([a for a in client.get("/reports/audit", headers=h).json() if a["action"] == "settings"]) == 1


@pytest.mark.parametrize("body, error", [
    ({"gstin": None}, "The company's GSTIN cannot be removed"),
    ({"gstin": "27AAPFU0939F1ZW"}, "This GSTIN's check character is wrong"),
    ({"gst_state_code": "29"}, None),                     # the state follows the GSTIN; it is not set on its own
])
def test_the_gstin_is_never_removed_or_invalid_and_the_state_not_set_alone(client, body, error):
    h = signup(client)
    r = client.patch("/company/settings", headers=h, json=body)
    assert r.status_code == 422, r.text
    if error:
        assert r.json()["error"] == error
    got = client.get("/company/settings", headers=h).json()
    assert (got["gstin"], got["gst_state_code"]) == (COMPANY_GSTIN, "27")
