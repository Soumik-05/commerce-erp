"""Excel import of master data and opening stock.

Rules: nothing is written unless the WHOLE file is valid (all-or-nothing). Re-importing the same file is a no-op
("unchanged"), never a duplicate. Opening stock posts Dr Inventory / Cr Opening Balance Equity through the normal
stock ledger, so books and stock stay reconciled. Only .xlsx, <= 5 MB, <= 5000 rows per sheet."""
import io
import zipfile
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook, load_workbook
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import gst
from app.core.audit import audit
from app.core.context import Ctx
from app.core.errors import DomainError
from app.modules.catalog import service as catalog
from app.modules.finance import service as finance
from app.modules.inventory import service as inventory
from app.modules.partners import service as partners
from app.modules.production import service as production

MAX_BYTES, MAX_ROWS, MAX_ERRORS = 5 * 1024 * 1024, 5000, 200
IMPORT_LOCK = 1229803599  # "IMPO": the advisory lock key space of committing imports, one lock per company
CENT = Decimal("0.01")
SHEETS: dict[str, list[str]] = {
    "Items": ["sku", "name", "kind", "uom", "reorder_level", "sale_price", "hsn_code", "gst_rate"],
    "Partners": ["kind", "name", "gstin", "state_code", "address"],
    "Warehouses": ["code", "name"],
    "BOMs": ["finished_sku", "output_qty", "component_sku", "qty"],
    "OpeningStock": ["sku", "warehouse_code", "qty", "unit_cost"],
}
OPTIONAL = {"address"}   # columns a sheet may leave out (files from before them still load)
README = [
    "Fill the sheets you need and leave the others empty. Do not rename sheets or column headings.",
    "Items: kind is raw or finished. Partners: kind is vendor or customer. BOMs: one row per component; repeat finished_sku and output_qty on each row.",
    "GST: every item needs gst_rate, a percentage from 0 to 40 with at most 2 decimals (for example 0, 5, 18 or 40); hsn_code is optional (4, 6 or 8 digits). Partners need state_code, the 2-digit GST state code (27 for Maharashtra), or a gstin, which names it; address is optional (at most 500 characters).",
    "OpeningStock: stock you hold today, per item and warehouse. It can only be loaded before any other stock movement for that item.",
    "Quantities allow 4 decimals, money 2 decimals (unit_cost 4). Importing the same file twice changes nothing.",
]


def template_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "README"
    for i, line in enumerate(README, 1):
        ws.cell(i, 1, line)
    for name, cols in SHEETS.items():
        wb.create_sheet(name).append(cols)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class Report:
    def __init__(self):
        self.errors: list[dict] = []
        self.sheets: dict[str, dict] = {n: {"rows": 0, "create": 0, "unchanged": 0} for n in SHEETS}
        self.truncated = False

    def err(self, sheet, row, message):
        if len(self.errors) >= MAX_ERRORS:
            self.truncated = True
        else:
            self.errors.append({"sheet": sheet, "row": row, "message": message})


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"   # rejected later by validation
    if isinstance(v, (int, float, Decimal)):
        return format(Decimal(str(v)), "f")
    return str(v).strip()


def _dec(text: str, dp: int, max_digits: int, positive: bool):
    try:
        d = Decimal(text)
    except InvalidOperation:
        return None
    if not d.is_finite() or "e" in text.lower():
        return None
    t = d.as_tuple()
    if -t.exponent > dp and d != d.quantize(Decimal(1).scaleb(-dp)) or len(t.digits) + max(t.exponent, 0) > max_digits:
        return None
    if d < 0 or (positive and d == 0):
        return None
    return d


def _read(data: bytes, rep: Report) -> dict[str, list[tuple[int, dict]]]:
    if len(data) > MAX_BYTES:
        raise DomainError(413, "File is larger than 5 MB")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise DomainError(422, "Please upload an Excel .xlsx file")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise DomainError(422, "This file could not be read as an Excel .xlsx workbook")
    rows: dict[str, list[tuple[int, dict]]] = {}
    for ws in wb.worksheets:
        if ws.title == "README":
            continue
        if ws.title not in SHEETS:
            rep.err(ws.title, 0, f"Unknown sheet. Expected: {', '.join(SHEETS)}")
            continue
        it = ws.iter_rows(values_only=True)
        header = [_cell(c).lower() for c in next(it, ())]
        missing = [c for c in SHEETS[ws.title] if c not in header and c not in OPTIONAL]
        if missing:
            rep.err(ws.title, 1, f"Missing column(s): {', '.join(missing)}")
            continue
        out = []
        for n, r in enumerate(it, start=2):
            vals = {h: _cell(c) for h, c in zip(header, r)}
            if not any(vals.values()):
                continue
            if len(out) >= MAX_ROWS:
                rep.err(ws.title, n, f"More than {MAX_ROWS} rows; split the file")
                break
            out.append((n, vals))
        rows[ws.title] = out
    return rows


def _one_commit_at_a_time(db: Session, tenant_id: int) -> None:
    """Committing imports of one company run one after another (R19): the second waits here, before it validates,
    so it sees what the first saved instead of breaking a unique constraint. Released when the transaction ends."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:space, :tenant)"), {"space": IMPORT_LOCK, "tenant": tenant_id})


def run_import(db: Session, ctx: Ctx, data: bytes, commit: bool) -> dict:
    t = ctx.tenant_id
    rep = Report()
    rows = _read(data, rep)
    if commit:
        _one_commit_at_a_time(db, t)
    for name, r in rows.items():
        rep.sheets[name]["rows"] = len(r)

    items = catalog.items_by_sku(db, t)
    whs = inventory.warehouses_by_code(db, t)
    partner_keys = partners.partner_keys(db, t)
    boms = production.bom_item_ids(db, t)
    plan = {"warehouses": [], "items": [], "partners": [], "boms": [], "stock": []}

    # ---- Warehouses
    seen = set()
    for n, v in rows.get("Warehouses", []):
        code, name = v["code"], v["name"]
        if not code or len(code) > 20 or not name or len(name) > 100:
            rep.err("Warehouses", n, "code (max 20) and name (max 100) are required"); continue
        if code in seen:
            rep.err("Warehouses", n, f"Duplicate code {code} in this file"); continue
        seen.add(code)
        if code in whs:
            rep.sheets["Warehouses"]["unchanged"] += 1
        else:
            rep.sheets["Warehouses"]["create"] += 1; plan["warehouses"].append((code, name))

    # ---- Items
    seen = set()
    new_kind: dict[str, str] = {}
    for n, v in rows.get("Items", []):
        sku, name, kind, uom = v["sku"], v["name"], v["kind"].lower(), v["uom"] or "pcs"
        rl = _dec(v["reorder_level"] or "0", 4, 14, False)
        sp = _dec(v["sale_price"] or "0", 2, 14, False)
        rate = _dec(v["gst_rate"], 2, 4, False) if v["gst_rate"] else None
        hsn = v["hsn_code"] or None
        problems = []
        if not sku or len(sku) > 50: problems.append("sku is required (max 50)")
        if not name or len(name) > 200: problems.append("name is required (max 200)")
        if kind not in ("raw", "finished"): problems.append("kind must be raw or finished")
        if len(uom) > 10: problems.append("uom is too long (max 10)")
        if rl is None: problems.append("reorder_level must be a number with up to 4 decimals")
        if sp is None: problems.append("sale_price must be a number with up to 2 decimals")
        if rate is None or not gst.valid_rate(rate):
            problems.append("gst_rate is required: a percentage from 0 to 40 with at most 2 decimals")
        if hsn is not None and not gst.valid_hsn(hsn): problems.append("hsn_code must have 4, 6 or 8 digits")
        if sku in seen: problems.append(f"Duplicate sku {sku} in this file")
        if problems:
            rep.err("Items", n, "; ".join(problems)); continue
        seen.add(sku); new_kind[sku] = kind
        if sku in items:
            rep.sheets["Items"]["unchanged"] += 1
            if items[sku].kind != kind:
                rep.err("Items", n, f"{sku} already exists as {items[sku].kind}; kind cannot change")
        else:
            rep.sheets["Items"]["create"] += 1; plan["items"].append((sku, name, kind, uom, rl, sp, rate, hsn))

    def kind_of(sku):
        return items[sku].kind if sku in items else new_kind.get(sku)

    # ---- Partners
    seen = set()
    for n, v in rows.get("Partners", []):
        kind, name = v["kind"].lower(), v["name"]
        if kind not in ("vendor", "customer") or not name or len(name) > 200:
            rep.err("Partners", n, "kind must be vendor or customer; name is required (max 200)"); continue
        gstin, state, problem = partners.gst_problem(v["gstin"] or None, v["state_code"] or None)
        if problem:
            rep.err("Partners", n, problem); continue
        addr = partners.address(v.get("address"))
        if addr and len(addr) > 500:
            rep.err("Partners", n, "address is too long (max 500)"); continue
        key = (kind, name.lower())
        if key in seen:
            rep.err("Partners", n, f"Duplicate {kind} {name} in this file"); continue
        seen.add(key)
        if key in partner_keys:
            rep.sheets["Partners"]["unchanged"] += 1
        else:
            rep.sheets["Partners"]["create"] += 1; plan["partners"].append((kind, name, gstin, state, addr))

    # ---- BOMs
    groups: dict[str, dict] = {}
    for n, v in rows.get("BOMs", []):
        fin, comp = v["finished_sku"], v["component_sku"]
        oq, q = _dec(v["output_qty"] or "1", 4, 14, True), _dec(v["qty"], 4, 14, True)
        problems = []
        if kind_of(fin) != "finished": problems.append(f"{fin or '(blank)'} is not a finished item")
        if kind_of(comp) is None: problems.append(f"component {comp or '(blank)'} is not an item")
        if fin == comp: problems.append("a BOM cannot contain itself")
        if oq is None: problems.append("output_qty must be a positive number")
        if q is None: problems.append("qty must be a positive number")
        if problems:
            rep.err("BOMs", n, "; ".join(problems)); continue
        g = groups.setdefault(fin, {"oq": oq, "lines": {}, "row": n})
        if g["oq"] != oq: rep.err("BOMs", n, f"output_qty differs between rows of {fin}"); continue
        if comp in g["lines"]: rep.err("BOMs", n, f"Component {comp} repeated for {fin}"); continue
        g["lines"][comp] = q
    for fin, g in groups.items():
        if fin in items and items[fin].id in boms:
            rep.sheets["BOMs"]["unchanged"] += 1
        else:
            rep.sheets["BOMs"]["create"] += 1; plan["boms"].append((fin, g["oq"], g["lines"]))

    # ---- Opening stock
    opening, other = inventory.opening_stock_state(db, t)
    seen, total_value = set(), Decimal("0")
    for n, v in rows.get("OpeningStock", []):
        sku, wc = v["sku"], v["warehouse_code"]
        q, c = _dec(v["qty"], 4, 14, True), _dec(v["unit_cost"], 4, 14, False)
        problems = []
        if kind_of(sku) is None: problems.append(f"{sku or '(blank)'} is not an item")
        if wc not in whs and wc not in {w[0] for w in plan["warehouses"]}: problems.append(f"{wc or '(blank)'} is not a warehouse")
        if q is None: problems.append("qty must be a positive number")
        if c is None: problems.append("unit_cost must be a number with up to 4 decimals")
        if (sku, wc) in seen: problems.append(f"Duplicate {sku} / {wc} in this file")
        if not problems and sku in items and wc in whs:
            k = (items[sku].id, whs[wc].id)
            if k in other: problems.append("this item/warehouse already has stock movements; opening stock must come first")
            elif k in opening and Decimal(opening[k]) != q: problems.append(f"already loaded with a different quantity ({opening[k]})")
            elif k in opening:
                seen.add((sku, wc)); rep.sheets["OpeningStock"]["unchanged"] += 1; continue
        if problems:
            rep.err("OpeningStock", n, "; ".join(problems)); continue
        seen.add((sku, wc))
        value = (q * c).quantize(CENT)
        if value > Decimal("9999999999999999"): rep.err("OpeningStock", n, "value is too large"); continue
        total_value += value
        rep.sheets["OpeningStock"]["create"] += 1; plan["stock"].append((sku, wc, q, c, value))

    ok = not rep.errors
    report = {"ok": ok, "committed": False, "errors": rep.errors, "errors_truncated": rep.truncated,
              "sheets": rep.sheets, "opening_stock_value": str(total_value)}
    if not (ok and commit):
        return report

    # ---- write everything in ONE transaction
    for code, name in plan["warehouses"]:
        whs[code] = inventory.add_warehouse(db, t, code, name)
    for sku, name, kind, uom, rl, sp, rate, hsn in plan["items"]:
        items[sku] = catalog.add_item(db, t, sku=sku, name=name, kind=kind, uom=uom, reorder_level=rl, sale_price=sp,
                                      gst_rate=rate, hsn_code=hsn)
    for kind, name, gstin, state, addr in plan["partners"]:
        partners.add_partner(db, t, kind, name, gstin, state, addr)
    db.flush()
    for fin, oq, lines in plan["boms"]:
        production.add_bom(db, t, items[fin].id, oq, [(items[c].id, q) for c, q in lines.items()])
    db.flush()
    loaded = Decimal("0")
    stock = sorted(plan["stock"], key=lambda s: (items[s[0]].id, whs[s[1]].id))
    day = finance.posting_date(db, t)   # opening stock is dated the day it is loaded
    inventory.lock_balances(db, t, receipts=[(items[sku].id, whs[wc].id) for sku, wc, *_ in stock])
    # Validation found no other movement for these rows, but a receipt or shipment may have committed since; with
    # the rows locked nothing new can, so look again (R19).
    _, moved = inventory.opening_stock_state(db, t)
    late = [{"sku": sku, "warehouse_code": wc} for sku, wc, *_ in stock if (items[sku].id, whs[wc].id) in moved]
    if late:
        raise DomainError(409, "Stock moved while the import ran; opening stock must come first. Nothing was saved", late)
    for sku, wc, q, c, value in stock:
        loaded += inventory.receive(db, ctx, items[sku].id, whs[wc].id, q, c, "OPENING", items[sku].id, total_value=value,
                                    entry_date=day).value
    if loaded:
        finance.ensure_account(db, t, "3000", "Opening Balance Equity", "equity")
        finance.post_journal(db, t, "OPENING", 0, "Opening stock", [("1200", loaded, 0), ("3000", 0, loaded)],
                             entry_date=day, user_id=ctx.user_id)
    audit(db, ctx, "import", 0, "commit", {k: v["create"] for k, v in rep.sheets.items()})
    db.flush()

    # ---- reconciliation: stock valuation vs the books
    stock_value = inventory.stock_value_total(db, t)
    gl = next((Decimal(str(r["balance"])) for r in finance.trial_balance(db, t) if r["code"] == "1200"), Decimal("0"))
    by_wh = inventory.value_by_warehouse(db, t)
    if stock_value != gl:
        raise DomainError(500, "Import would leave the books and stock out of balance; nothing was saved")
    db.commit()
    report.update(committed=True, reconciliation={"stock_value": str(stock_value), "gl_inventory": str(gl),
                                                  "matches": True, "by_warehouse": by_wh})
    return report
