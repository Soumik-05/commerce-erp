"""Addresses (roadmap 1.5: a GST tax invoice names the supplier's and the recipient's address, rule 46). The company and
each customer or supplier have an optional postal address (at most 500 characters, kept as typed, trimmed; empty is
none), changed by an admin and audited; invoices freeze them when made."""
import pytest

from tests.conftest import book, signup, user

ADDRESS = "Plot 12, MIDC Industrial Area\nBhosari, Pune 411026\nMaharashtra"


@pytest.fixture
def h(client):
    return signup(client)


def partners(client, h) -> dict:
    return {p["name"]: p for p in client.get("/partners", headers=h).json()}


def test_a_partner_has_an_address_kept_as_typed_and_changed_audited(client, h):
    r = client.post("/partners", headers=h, json={"kind": "customer", "name": "Mumbai Mart", "state_code": "27",
                                                  "address": f"  {ADDRESS}  "})
    assert r.status_code == 201, r.text
    assert partners(client, h)["Mumbai Mart"]["address"] == ADDRESS                 # line breaks kept, ends trimmed
    assert client.post("/partners", headers=h, json={"kind": "vendor", "name": "Farmer", "state_code": "27"}).status_code == 201
    assert partners(client, h)["Farmer"]["address"] is None
    pid = r.json()["id"]
    r = client.patch(f"/partners/{pid}", headers=h, json={"address": "Shop 4, Linking Road, Mumbai 400050"})
    assert r.status_code == 200 and r.json()["address"] == "Shop 4, Linking Road, Mumbai 400050"
    r = client.patch(f"/partners/{pid}", headers=h, json={"address": "   "})          # empty: none
    assert r.status_code == 200 and r.json()["address"] is None
    log = [a["detail"]["changes"] for a in client.get("/reports/audit", headers=h).json()
           if a["entity"] == "partner" and a["action"] == "update"]
    assert log == [{"address": {"from": "Shop 4, Linking Road, Mumbai 400050", "to": None}},
                   {"address": {"from": ADDRESS, "to": "Shop 4, Linking Road, Mumbai 400050"}}]


def test_an_address_has_at_most_500_characters(client, h):
    r = client.post("/partners", headers=h, json={"kind": "customer", "name": "Long", "state_code": "27", "address": "x" * 501})
    assert r.status_code == 422
    assert client.post("/partners", headers=h, json={"kind": "customer", "name": "Long", "state_code": "27",
                                                     "address": "x" * 500}).status_code == 201


def test_the_company_has_an_address_in_its_settings_changed_by_an_admin_audited(client, h):
    assert client.get("/company/settings", headers=h).json()["address"] is None
    r = client.patch("/company/settings", headers=h, json={"address": ADDRESS})
    assert r.status_code == 200 and r.json()["address"] == ADDRESS
    [entry] = [a for a in client.get("/reports/audit", headers=h).json() if a["action"] == "settings"]
    assert entry["detail"] == {"changes": {"address": {"from": None, "to": ADDRESS}}}
    r = client.patch("/company/settings", headers=h, json={"address": None})            # it may be cleared
    assert r.status_code == 200 and r.json()["address"] is None
    assert client.patch("/company/settings", headers=h, json={"address": "y" * 501}).status_code == 422
    seller = user(client, {"h": h}, "sales@acme.com", "sales")
    assert client.patch("/company/settings", headers=seller, json={"address": "nope"}).status_code == 403


def test_the_excel_import_takes_an_optional_address_column(client, h):
    with_address = book(Partners=[["kind", "name", "gstin", "state_code", "address"],
                                  ["customer", "Mumbai Mart", None, "27", ADDRESS]])
    r = client.post("/imports/commit", headers=h, files={"file": ("p.xlsx", with_address, "application/octet-stream")})
    assert r.status_code == 200 and r.json()["committed"], r.text
    without = book(Partners=[["kind", "name", "gstin", "state_code"], ["vendor", "Farmer", None, "27"]])
    r = client.post("/imports/commit", headers=h, files={"file": ("p.xlsx", without, "application/octet-stream")})
    assert r.status_code == 200 and r.json()["committed"], r.text               # files from before still load
    got = partners(client, h)
    assert (got["Mumbai Mart"]["address"], got["Farmer"]["address"]) == (ADDRESS, None)
    too_long = book(Partners=[["kind", "name", "gstin", "state_code", "address"], ["vendor", "V", None, "27", "z" * 501]])
    r = client.post("/imports/preview", headers=h, files={"file": ("p.xlsx", too_long, "application/octet-stream")})
    assert "address is too long (max 500)" in " | ".join(e["message"] for e in r.json()["errors"])
