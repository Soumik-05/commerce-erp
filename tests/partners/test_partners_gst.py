"""Customers and suppliers for GST (roadmap 1.4): a GST state code (the place of supply of a customer's orders, the
state a supplier charges from), and an optional GSTIN checked by format and check character, stored upper case without
spaces. With a GSTIN the state comes from it (and must agree when both are given); a customer with one is B2B.
PATCH /partners/{id} changes them, audited."""
import pytest

from tests.conftest import COMPANY_GSTIN, gstin, signup, user

KA = gstin("29")   # a GSTIN registered in Karnataka


@pytest.fixture
def h(client):
    return signup(client)


def partners(client, h) -> dict:
    return {p["name"]: p for p in client.get("/partners", headers=h).json()}


def add(client, h, **body):
    return client.post("/partners", headers=h, json={"kind": "customer", "name": "FreshMart", **body})


def test_a_customer_with_a_gstin_is_b2b_and_its_state_comes_from_the_gstin(client, h):
    r = add(client, h, gstin=f" {KA[:5].lower()} {KA[5:]} ")             # as typed: case and spaces do not matter
    assert r.status_code == 201, r.text
    p = partners(client, h)["FreshMart"]
    assert (p["gstin"], p["state_code"], p["b2b"]) == (KA, "29", True)
    assert add(client, h, name="Walk-in", state_code="27").status_code == 201
    walk_in = partners(client, h)["Walk-in"]
    assert (walk_in["gstin"], walk_in["state_code"], walk_in["b2b"]) == (None, "27", False)
    assert add(client, h, name="Both", gstin=KA, state_code="29").status_code == 201


@pytest.mark.parametrize("body, error", [
    ({}, "A GST state code is needed (or a GSTIN, which names it)"),
    ({"state_code": "25"}, "Not a GST state code: 25"),
    ({"state_code": "99"}, "Not a GST state code: 99"),
    ({"gstin": KA[:14] + ("A" if KA[14] != "A" else "B")}, "This GSTIN's check character is wrong"),
    ({"gstin": "27AAPFU0939F1Z"}, "A GSTIN has 15 characters"),
    ({"gstin": "NOTAGSTIN123456"}, "This is not a GSTIN"),
    ({"gstin": KA, "state_code": "27"}, "This GSTIN is registered in state 29, not 27"),
])
def test_bad_states_and_gstins_are_refused_with_what_is_wrong(client, h, body, error):
    r = add(client, h, **body)
    assert r.status_code == 422 and r.json()["error"] == error, r.text
    assert "FreshMart" not in partners(client, h)


@pytest.mark.parametrize("state", ["7", "007", "AB", 27])
def test_a_state_code_is_two_digits(client, h, state):
    assert add(client, h, state_code=state).status_code == 422


def test_suppliers_too(client, h):
    assert client.post("/partners", headers=h, json={"kind": "vendor", "name": "Spice Co", "gstin": COMPANY_GSTIN}).status_code == 201
    assert client.post("/partners", headers=h, json={"kind": "vendor", "name": "Farmer", "state_code": "29"}).status_code == 201
    got = partners(client, h)
    assert (got["Spice Co"]["state_code"], got["Farmer"]["gstin"], got["Farmer"]["state_code"]) == ("27", None, "29")


def test_an_admin_changes_a_partners_gstin_state_name_and_terms_audited(client, h):
    pid = add(client, h, state_code="27").json()["id"]
    r = client.patch(f"/partners/{pid}", headers=h, json={"gstin": KA})
    assert r.status_code == 200, r.text
    assert (r.json()["gstin"], r.json()["state_code"], r.json()["b2b"]) == (KA, "29", True)   # the state follows it
    r = client.patch(f"/partners/{pid}", headers=h, json={"gstin": None, "name": "FreshMart Retail", "payment_terms_days": 15})
    assert (r.json()["gstin"], r.json()["state_code"], r.json()["b2b"], r.json()["name"]) == (None, "29", False, "FreshMart Retail")
    r = client.patch(f"/partners/{pid}", headers=h, json={"state_code": "33"})
    assert r.json()["state_code"] == "33"
    log = [a["detail"]["changes"] for a in client.get("/reports/audit", headers=h).json()
           if a["entity"] == "partner" and a["action"] == "update"]
    assert log == [{"state_code": {"from": "29", "to": "33"}},
                   {"gstin": {"from": KA, "to": None}, "name": {"from": "FreshMart", "to": "FreshMart Retail"},
                    "payment_terms_days": {"from": 30, "to": 15}},
                   {"gstin": {"from": None, "to": KA}, "state_code": {"from": "27", "to": "29"}}]


@pytest.mark.parametrize("body, error", [
    ({"state_code": "27"}, "This GSTIN is registered in state 29, not 27"),      # its GSTIN says 29
    ({"gstin": "27AAPFU0939F1ZW"}, "This GSTIN's check character is wrong"),
    ({"state_code": None}, "A GST state code is needed (or a GSTIN, which names it)"),
])
def test_a_change_that_leaves_the_gstin_and_state_disagreeing_or_invalid_is_refused(client, h, body, error):
    pid = add(client, h, gstin=KA).json()["id"]
    r = client.patch(f"/partners/{pid}", headers=h, json=body)
    assert r.status_code == 422 and r.json()["error"] == error, r.text
    assert (partners(client, h)["FreshMart"]["gstin"], partners(client, h)["FreshMart"]["state_code"]) == (KA, "29")


@pytest.mark.parametrize("body", [{}, {"kind": "vendor"}, {"payment_terms_days": 400}, {"name": ""}])
def test_an_empty_or_not_allowed_change_is_a_422(client, h, body):
    pid = add(client, h, state_code="27").json()["id"]
    assert client.patch(f"/partners/{pid}", headers=h, json=body).status_code == 422


def test_only_admins_change_partners_of_their_own_company(client, h):
    pid = add(client, h, state_code="27").json()["id"]
    seller = user(client, {"h": h}, "sales@acme.com", "sales")
    assert client.patch(f"/partners/{pid}", headers=seller, json={"state_code": "29"}).status_code == 403
    other = signup(client, "Other Co", "boss@other.com")
    r = client.patch(f"/partners/{pid}", headers=other, json={"state_code": "29"})
    assert r.status_code == 404 and r.json()["error"] == "Partner not found"
    assert partners(client, h)["FreshMart"]["state_code"] == "27"


def test_the_gst_state_codes_are_listed_for_the_screens(client, h):
    r = client.get("/gst/states", headers=h)
    assert r.status_code == 200
    states = r.json()
    assert len(states) == 37 and states[0] == {"code": "01", "name": "Jammu and Kashmir"}
    assert {"code": "27", "name": "Maharashtra"} in states and not any(s["code"] in ("25", "28", "99") for s in states)
    assert client.get("/gst/states").status_code == 401
