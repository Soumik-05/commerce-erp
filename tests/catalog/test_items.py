"""Items carry their GST rate and HSN code (roadmap 1.4). The rate is data, required, 0 to 40 with at most 2 decimals
(GST 2.0 has no 12 or 28 % slab, but nothing here knows slabs); the HSN has 4, 6 or 8 digits and is optional.
PATCH /items/{id} changes them, audited; documents already made keep what they were computed with."""
import pytest

from tests.conftest import signup, user

ITEM = {"sku": "CHIPS", "name": "Potato chips 200 g", "kind": "finished", "gst_rate": "5", "hsn_code": "20052000"}


@pytest.fixture
def h(client):
    return signup(client)


def items(client, h) -> dict:
    return {i["sku"]: i for i in client.get("/items", headers=h).json()}


def test_an_item_has_its_gst_rate_and_hsn_code(client, h):
    r = client.post("/items", headers=h, json=ITEM)
    assert r.status_code == 201, r.text
    assert client.post("/items", headers=h, json={"sku": "SALT", "name": "Salt", "kind": "raw", "gst_rate": "0"}).status_code == 201
    got = items(client, h)
    assert (got["CHIPS"]["gst_rate"], got["CHIPS"]["hsn_code"]) == ("5.00", "20052000")
    assert (got["SALT"]["gst_rate"], got["SALT"]["hsn_code"]) == ("0.00", None)


def test_the_rate_is_required_and_has_no_default(client, h):
    body = {k: v for k, v in ITEM.items() if k != "gst_rate"}
    r = client.post("/items", headers=h, json=body)
    assert r.status_code == 422 and any(e["loc"][-1] == "gst_rate" for e in r.json()["detail"])
    assert items(client, h) == {}


@pytest.mark.parametrize("rate", ["-0.01", "40.01", "12.345", "100", "abc", None])
def test_a_rate_outside_0_to_40_or_with_more_than_2_decimals_is_refused(client, h, rate):
    assert client.post("/items", headers=h, json={**ITEM, "gst_rate": rate}).status_code == 422


@pytest.mark.parametrize("rate", ["0", "0.25", "3", "5", "18", "40", "12", "28", "7.50"])
def test_any_rate_from_0_to_40_is_taken_as_data(client, h, rate):
    assert client.post("/items", headers=h, json={**ITEM, "gst_rate": rate}).status_code == 201


@pytest.mark.parametrize("hsn", ["190", "19059", "1905901", "190590101", "19O5", "1905 ", ""])
def test_an_hsn_code_has_4_6_or_8_digits(client, h, hsn):
    assert client.post("/items", headers=h, json={**ITEM, "hsn_code": hsn}).status_code == 422


def test_an_admin_changes_an_items_rate_and_hsn_and_the_change_is_audited(client, h):
    item = client.post("/items", headers=h, json=ITEM).json()["id"]
    r = client.patch(f"/items/{item}", headers=h, json={"gst_rate": "18", "hsn_code": "1905"})
    assert r.status_code == 200, r.text
    assert (r.json()["gst_rate"], r.json()["hsn_code"], r.json()["sku"]) == ("18.00", "1905", "CHIPS")
    assert (items(client, h)["CHIPS"]["gst_rate"], items(client, h)["CHIPS"]["hsn_code"]) == ("18.00", "1905")
    r = client.patch(f"/items/{item}", headers=h, json={"hsn_code": None, "name": "Chips", "sale_price": "20"})
    assert (r.json()["hsn_code"], r.json()["name"], r.json()["sale_price"]) == (None, "Chips", "20.00")
    log = [a for a in client.get("/reports/audit", headers=h).json() if a["entity"] == "item" and a["action"] == "update"]
    assert [a["detail"]["changes"] for a in log] == [
        {"hsn_code": {"from": "1905", "to": None}, "name": {"from": "Potato chips 200 g", "to": "Chips"},
         "sale_price": {"from": "0.00", "to": "20.00"}},
        {"gst_rate": {"from": "5.00", "to": "18.00"}, "hsn_code": {"from": "20052000", "to": "1905"}}]
    assert client.patch(f"/items/{item}", headers=h, json={"gst_rate": "18.00"}).status_code == 200   # no change
    assert len([a for a in client.get("/reports/audit", headers=h).json() if a["action"] == "update"]) == 2


@pytest.mark.parametrize("body", [{}, {"gst_rate": "41"}, {"gst_rate": None}, {"hsn_code": "12345"}, {"sku": "X"},
                                  {"kind": "raw"}, {"name": ""}])
def test_a_change_that_is_empty_invalid_or_not_allowed_is_refused(client, h, body):
    item = client.post("/items", headers=h, json=ITEM).json()["id"]
    assert client.patch(f"/items/{item}", headers=h, json=body).status_code == 422
    assert items(client, h)["CHIPS"]["gst_rate"] == "5.00"


def test_only_admins_change_items_of_their_own_company(client, h):
    item = client.post("/items", headers=h, json=ITEM).json()["id"]
    seller = user(client, {"h": h}, "sales@acme.com", "sales")
    assert client.patch(f"/items/{item}", headers=seller, json={"gst_rate": "18"}).status_code == 403
    other = signup(client, "Other Co", "boss@other.com")
    r = client.patch(f"/items/{item}", headers=other, json={"gst_rate": "18"})
    assert r.status_code == 404 and r.json()["error"] == "Item not found"
    assert client.patch("/items/999999", headers=h, json={"gst_rate": "18"}).status_code == 404
    assert items(client, h)["CHIPS"]["gst_rate"] == "5.00"
