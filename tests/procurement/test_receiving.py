"""Goods receipts."""



def test_over_receipt_rejected(client, world):
    w = world
    po = client.post("/purchase-orders", headers=w["h"], json={"vendor_id": w["vendor"], "lines": [
        {"item_id": w["steel"], "qty": "10", "unit_price": "10"}]}).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"])
    r = client.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={
        "warehouse_id": w["wh"], "lines": [{"line_id": po["lines"][0]["id"], "qty": "11"}]})
    assert r.status_code == 409
