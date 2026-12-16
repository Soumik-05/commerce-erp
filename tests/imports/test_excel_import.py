"""Excel import: all-or-nothing, idempotent, reconciled, admin only."""
import io
import zipfile

import pytest

from tests.conftest import book, gstin, login, signup

ITEM_HEAD = ["sku", "name", "kind", "uom", "reorder_level", "sale_price", "hsn_code", "gst_rate"]
WB = gstin("19")   # a supplier registered in West Bengal


GOOD = dict(
    Items=[ITEM_HEAD,
           ["STEEL", "Steel rod", "raw", "kg", 50, 0, "7214", 18], ["BOLT", "Bolt", "raw", "pcs", 0, 0, None, 18],
           ["WIDGET", "Widget", "finished", "pcs", 0, 500.5, "19059010", 5]],
    Partners=[["kind", "name", "gstin", "state_code"], ["vendor", "SteelCo", WB, None], ["customer", "BuyerCo", None, "27"]],
    Warehouses=[["code", "name"], ["MAIN", "Main godown"]],
    BOMs=[["finished_sku", "output_qty", "component_sku", "qty"], ["WIDGET", 1, "STEEL", 2], ["WIDGET", 1, "BOLT", 4]],
    OpeningStock=[["sku", "warehouse_code", "qty", "unit_cost"], ["STEEL", "MAIN", 100, 10], ["BOLT", "MAIN", 400, 0.5]],
)


def post(client, h, path, data, name="x.xlsx"):
    return client.post(f"/imports/{path}", headers=h, files={"file": (name, data, "application/octet-stream")})


@pytest.fixture
def admin(client):
    return signup(client)


def errors(r):
    return [(e["sheet"], e["row"], e["message"]) for e in r.json()["errors"]]


def test_template_is_admin_only_and_importable_shape(client, admin):
    r = client.get("/imports/template", headers=admin)
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "spreadsheetml" in r.headers["content-type"]
    client.post("/users", headers=admin, json={"email": "w@acme.com", "password": "supersecret1", "role": "warehouse"})
    assert client.get("/imports/template", headers=login(client, "w@acme.com")).status_code == 403
    assert post(client, login(client, "w@acme.com"), "commit", book(**GOOD)).status_code == 403
    pre = post(client, admin, "preview", r.content).json()      # an untouched template validates (nothing to import)
    assert pre["ok"] and all(s["rows"] == 0 for s in pre["sheets"].values())


def test_preview_writes_nothing(client, admin):
    r = post(client, admin, "preview", book(**GOOD)).json()
    assert r["ok"] and not r["committed"]
    assert r["sheets"]["Items"]["create"] == 3 and r["sheets"]["OpeningStock"]["create"] == 2
    assert r["opening_stock_value"] == "1200.00"          # 100*10 + 400*0.5
    assert client.get("/items", headers=admin).json() == []
    assert client.get("/warehouses", headers=admin).json() == []


def test_commit_loads_everything_and_reconciles(client, admin):
    r = post(client, admin, "commit", book(**GOOD)).json()
    assert r["ok"] and r["committed"], r
    assert r["reconciliation"]["matches"] and r["reconciliation"]["stock_value"] == r["reconciliation"]["gl_inventory"] == "1200.00"
    assert r["reconciliation"]["by_warehouse"] == [{"warehouse": "MAIN", "items": 2, "qty": "500.0000", "value": "1200.00"}]
    assert {i["sku"] for i in client.get("/items", headers=admin).json()} == {"STEEL", "BOLT", "WIDGET"}
    assert [p["name"] for p in client.get("/partners?kind=vendor", headers=admin).json()] == ["SteelCo"]
    got = {i["sku"]: (i["hsn_code"], i["gst_rate"]) for i in client.get("/items", headers=admin).json()}
    assert got == {"STEEL": ("7214", "18.00"), "BOLT": (None, "18.00"), "WIDGET": ("19059010", "5.00")}   # roadmap 1.4
    got = {p["name"]: (p["gstin"], p["state_code"]) for p in client.get("/partners", headers=admin).json()}
    assert got == {"SteelCo": (WB, "19"), "BuyerCo": (None, "27")}
    assert client.get("/reports/stock-ledger/reconcile", headers=admin).json()["consistent"]
    tb = {a["code"]: a for a in client.get("/reports/trial-balance", headers=admin).json()["accounts"]}
    assert tb["1200"]["balance"] == "1200.00" and tb["3000"]["balance"] == "-1200.00"
    # the imported data is usable: build 10 widgets from the opening stock using the imported BOM
    items = {i["sku"]: i["id"] for i in client.get("/items", headers=admin).json()}
    wh = client.get("/warehouses", headers=admin).json()[0]["id"]
    mo = client.post("/production-orders", headers=admin, json={"item_id": items["WIDGET"], "warehouse_id": wh, "qty": "10"}).json()
    assert client.post(f"/production-orders/{mo['id']}/release", headers=admin).status_code == 200
    done = client.post(f"/production-orders/{mo['id']}/complete", headers=admin)
    assert done.status_code == 200 and done.json()["cost"] == "220.00"      # 20 steel x 10 + 40 bolts x 0.5


def test_reimporting_the_same_file_changes_nothing(client, admin):
    post(client, admin, "commit", book(**GOOD))
    before = client.get("/reports/stock", headers=admin).json()
    r = post(client, admin, "commit", book(**GOOD)).json()
    assert r["ok"] and all(s["create"] == 0 for s in r["sheets"].values())
    assert r["sheets"]["Items"]["unchanged"] == 3 and r["sheets"]["OpeningStock"]["unchanged"] == 2
    assert client.get("/reports/stock", headers=admin).json() == before
    assert len(client.get("/items", headers=admin).json()) == 3


def test_one_bad_row_means_nothing_is_saved_and_all_problems_are_listed(client, admin):
    bad = {**GOOD, "Items": GOOD["Items"] + [["BOLT", "dup", "raw", "pcs", 0, 0, None, 18], ["X1", "", "weird", "pcs", "abc", -1, None, 18]],
           "OpeningStock": GOOD["OpeningStock"] + [["NOPE", "MAIN", 1, 1], ["STEEL", "ZZZ", 1.00001, 1]]}
    r = post(client, admin, "commit", book(**bad))
    j = r.json()
    assert not j["ok"] and not j["committed"]
    msgs = " | ".join(m for _, _, m in errors(r))
    assert "Duplicate sku BOLT" in msgs and "kind must be raw or finished" in msgs and "NOPE is not an item" in msgs
    assert "ZZZ is not a warehouse" in msgs and "qty must be a positive number" in msgs
    assert all(row >= 2 for _, row, _ in errors(r))
    assert client.get("/items", headers=admin).json() == []                    # nothing leaked in


@pytest.mark.parametrize("sheets,needle", [
    ({"Items": [["sku", "name"], ["A", "b"]]}, "Missing column"),
    ({"Stuff": [["a"], [1]]}, "Unknown sheet"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, "1e3", None, 18]]}, "sale_price"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 1.234, None, 18]]}, "sale_price"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 0, None, 18], ["B", "b", "finished", "pcs", 0, 0, None, 18]],
      "BOMs": [["finished_sku", "output_qty", "component_sku", "qty"], ["B", 1, "B", 1], ["A", 1, "A", 1]]}, "cannot contain itself"),
    # roadmap 1.4: the rate is required, the HSN optional, partners need a state or a GSTIN naming it
    ({"Items": [["sku", "name", "kind", "uom", "reorder_level", "sale_price"], ["A", "a", "raw", "pcs", 0, 0]]},
     "Missing column(s): hsn_code, gst_rate"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 0, None, None]]}, "gst_rate is required: a percentage from 0 to 40"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 0, None, 40.01]]}, "gst_rate is required: a percentage from 0 to 40"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 0, None, "12.345"]]}, "gst_rate is required: a percentage from 0 to 40"),
    ({"Items": [ITEM_HEAD, ["A", "a", "raw", "pcs", 0, 0, "123", 5]]}, "hsn_code must have 4, 6 or 8 digits"),
    ({"Partners": [["kind", "name", "gstin"], ["vendor", "V", None]]}, "Missing column(s): state_code"),
    ({"Partners": [["kind", "name", "gstin", "state_code"], ["vendor", "V", None, None]]},
     "A GST state code is needed (or a GSTIN, which names it)"),
    ({"Partners": [["kind", "name", "gstin", "state_code"], ["vendor", "V", None, "25"]]}, "Not a GST state code: 25"),
    ({"Partners": [["kind", "name", "gstin", "state_code"], ["vendor", "V", "27AAPFU0939F1ZW", None]]},
     "This GSTIN's check character is wrong"),
    ({"Partners": [["kind", "name", "gstin", "state_code"], ["vendor", "V", WB, "27"]]},
     "This GSTIN is registered in state 19, not 27"),
])
def test_validation_messages(client, admin, sheets, needle):
    r = post(client, admin, "preview", book(**sheets))
    assert r.status_code == 200 and not r.json()["ok"]
    assert needle in " | ".join(m for _, _, m in errors(r))


def test_opening_stock_conflicts_are_refused(client, admin):
    post(client, admin, "commit", book(**GOOD))
    changed = {**GOOD, "OpeningStock": [["sku", "warehouse_code", "qty", "unit_cost"], ["STEEL", "MAIN", 90, 10]]}
    assert "different quantity" in " ".join(m for _, _, m in errors(post(client, admin, "commit", book(**changed))))
    # a PO receipt creates a normal stock movement, after which opening stock for that item is no longer allowed
    h = admin
    items = {i["sku"]: i["id"] for i in client.get("/items", headers=h).json()}
    vendor = client.get("/partners?kind=vendor", headers=h).json()[0]["id"]
    wh = client.get("/warehouses", headers=h).json()[0]["id"]
    po = client.post("/purchase-orders", headers=h, json={"vendor_id": vendor, "lines": [{"item_id": items["WIDGET"], "qty": "1", "unit_price": "1"}]}).json()
    client.post(f"/purchase-orders/{po['id']}/approve", headers=h)
    client.post(f"/purchase-orders/{po['id']}/receive", headers=h, json={"warehouse_id": wh, "lines": [{"line_id": po["lines"][0]["id"], "qty": "1"}]})
    late = {"OpeningStock": [["sku", "warehouse_code", "qty", "unit_cost"], ["WIDGET", "MAIN", 5, 1]]}
    assert "stock movements" in " ".join(m for _, _, m in errors(post(client, h, "commit", book(**late))))


def test_bad_files_are_rejected_cleanly(client, admin):
    assert post(client, admin, "preview", b"not a workbook").status_code == 422
    z = io.BytesIO(); zipfile.ZipFile(z, "w").writestr("a.txt", "hi")
    assert post(client, admin, "preview", z.getvalue()).status_code == 422
    assert post(client, admin, "preview", b"PK" + b"0" * (5 * 1024 * 1024 + 10)).status_code == 413
    assert client.post("/imports/preview", headers=admin).status_code == 422          # no file at all


def test_import_is_tenant_scoped(client, admin):
    post(client, admin, "commit", book(**GOOD))
    other = signup(client, "Other", "o@o.com")
    r = post(client, other, "commit", book(**GOOD)).json()          # same SKUs are fine in another company
    assert r["ok"] and r["sheets"]["Items"]["create"] == 3
    assert len(client.get("/items", headers=other).json()) == 3 and len(client.get("/items", headers=admin).json()) == 3


def test_the_sample_workbook_imports(client, admin):
    """scripts/make_sample_import.py (README: try it locally) stays a valid import."""
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "scripts" / "make_sample_import.py"
    spec = importlib.util.spec_from_file_location("make_sample_import", path)
    sample = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sample)
    r = post(client, admin, "preview", book(**sample.DATA)).json()
    assert r["ok"], r["errors"]
