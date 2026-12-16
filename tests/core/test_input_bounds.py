"""Bounded API inputs: out-of-range numbers are a 422, never a 500."""
import pytest


@pytest.mark.parametrize("qty,price", [("1e20", "1"), ("1", "1e20"), ("1.123456789", "1"), ("1", "1.999"),
                                       ("1e14", "1"), ("NaN", "1"), ("1", "Infinity")])
def test_out_of_range_numbers_are_422_not_500(client, world, qty, price):
    r = client.post("/purchase-orders", headers=world["h"], json={"vendor_id": world["vendor"], "lines": [
        {"item_id": world["steel"], "qty": qty, "unit_price": price}]})
    assert r.status_code == 422, r.text


def test_huge_order_total_is_422(client, world):
    r = client.post("/purchase-orders", headers=world["h"], json={"vendor_id": world["vendor"], "lines": [
        {"item_id": world["steel"], "qty": "9999999999", "unit_price": "999999999999.99"}]})
    assert r.status_code == 422 and r.json()["error"] == "Order total is too large"


def test_master_data_bounds(client, world):
    h = world["h"]
    assert client.post("/items", headers=h, json={"sku": "X", "name": "n" * 201, "kind": "raw", "gst_rate": "18"}).status_code == 422
    assert client.post("/items", headers=h, json={"sku": "X", "name": "n", "kind": "raw", "sale_price": "1e20", "gst_rate": "18"}).status_code == 422
    assert client.post("/warehouses", headers=h, json={"code": "c" * 21, "name": "n"}).status_code == 422
    assert client.post("/sales-orders/1/payments", headers=h, json={"amount": "1e20"}).status_code == 422
