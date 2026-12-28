"""GST summary (roadmap 1.4): the output tax of the invoices, less that of the credit notes (1.7), and the input tax
of the supplier bills, less what supplier debit notes reversed (1.9), posted in a date range, by rate and type, with the
net per type. It owns no tables: it reads postings through finance, orders through
sales and bills through procurement, and checks each total against its account's movement in the range."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.errors import DomainError
from app.modules.finance import service as finance
from app.modules.procurement import service as procurement
from app.modules.sales import service as sales

ZERO, CENT = Decimal("0.00"), Decimal("0.01")
PARTS = ("cgst", "sgst", "igst")
OUTPUT = {"cgst": "2101", "sgst": "2102", "igst": "2103"}
INPUT = {"cgst": "1401", "sgst": "1402", "igst": "1403"}
FLAT = "2100"   # GST of orders from before 1.4 (one flat rate on the order total)


def _amounts() -> dict:
    return {"taxable": ZERO, **{p: ZERO for p in PARTS}}


def _rows(groups: dict, keys: tuple[str, ...]) -> list[dict]:
    """Rows of the groups that have an amount (a posting and its reversal in the range cancel out), by rate as a
    number (5 % before 18 %), then the other keys."""
    rows = [{**dict(zip(keys, k)), **{n: v.quantize(CENT) for n, v in a.items()}}
            for k, a in groups.items() if any(a.values())]
    return sorted(rows, key=lambda r: (r["rate"], *(str(r[k]) for k in keys[1:])))


def _totals(rows: list[dict]) -> dict:
    return {n: sum((r[n] for r in rows), ZERO) for n in ("taxable", *PARTS)}


def gst_summary(db: Session, tenant_id: int, start: date, end: date) -> dict:
    """Output tax: the invoices posted start to end (both included), per invoice line by rate, intra/inter and B2B
    (the buyer's GSTIN on the invoice) or B2C; orders from before 1.4 apart (flat: one rate on the total, unsplit). Input
    tax: the supplier bills posted in the range less those reversed in it, per line by rate and intra/inter
    (unregistered suppliers' bills carry none). Credit notes (roadmap 1.7): those issued in the range, by rate,
    intra/inter and B2B/B2C as their invoices (GSTR-1 reports them apart), flat ones apart; output_net: output less
    them. Supplier debit notes (roadmap 1.9): the input tax those issued in the range reversed, by rate and intra/inter
    (value-only lines reverse none); input_net: input less them. Net per type: output - credit notes - input_net
    (set-off rules are out of scope). Each total is checked against its account's movement in the range: matches."""
    if start > end:
        raise DomainError(422, "The start date is after the end date")
    entries = finance.entries_between(db, tenant_id, ("INVOICE", "SUPPLIER_BILL", "CREDIT_NOTE", "DEBIT_NOTE"), start, end)
    posted_invoices = [e for e in entries if e["ref_type"] == "INVOICE"]
    invoices = sales.invoices_by_entries(db, tenant_id, {e["reverses_id"] or e["id"] for e in posted_invoices})
    out, flat = defaultdict(_amounts), {"taxable": ZERO, "tax": ZERO}
    for e in posted_invoices:                 # each invoice's own lines (roadmap 1.5: an order may have several)
        sign, inv = (-1 if e["reverses_id"] else 1), invoices[e["reverses_id"] or e["id"]]
        if inv.tax_mode == "flat":
            flat["taxable"] += sign * inv.net_total
            flat["tax"] += sign * inv.tax_total
            continue
        for ln in inv.lines:
            row = out[(ln.gst_rate, inv.supply, "B2B" if inv.buyer_gstin else "B2C")]
            row["taxable"] += sign * ln.taxable_value
            for p in PARTS:
                row[p] += sign * getattr(ln, p)
    posted = [e for e in entries if e["ref_type"] == "SUPPLIER_BILL"]
    bills = procurement.bills_by_entries(db, tenant_id, {e["reverses_id"] or e["id"] for e in posted})
    inp = defaultdict(_amounts)
    for e in posted:
        sign, bill = (-1 if e["reverses_id"] else 1), bills.get(e["reverses_id"] or e["id"])
        if bill is None or bill.supply is None:      # before 1.4, or an unregistered supplier: no input tax
            continue
        for ln in bill.lines:
            row = inp[(ln.gst_rate, bill.supply)]
            row["taxable"] += sign * ln.value
            for p in PARTS:
                row[p] += sign * getattr(ln, p)
    issued = [e for e in entries if e["ref_type"] == "CREDIT_NOTE"]     # never reversed (append-only)
    notes = sales.credit_notes_by_entries(db, tenant_id, {e["id"] for e in issued})
    cn, cn_flat = defaultdict(_amounts), {"taxable": ZERO, "tax": ZERO}
    for e in issued:
        note = notes[e["id"]]
        if note.tax_mode == "flat":
            cn_flat["taxable"] += note.net_total
            cn_flat["tax"] += note.tax_total
            continue
        for ln in note.lines:
            row = cn[(ln.gst_rate, note.supply, "B2B" if note.buyer_gstin else "B2C")]
            row["taxable"] += ln.taxable_value
            for p in PARTS:
                row[p] += getattr(ln, p)
    debit_notes = procurement.debit_notes_by_entries(db, tenant_id, [e["id"] for e in entries if e["ref_type"] == "DEBIT_NOTE"])
    dn = defaultdict(_amounts)
    for note in debit_notes.values():                 # never reversed (append-only)
        for ln in note.lines:
            if ln.gst_reversed:
                row = dn[(ln.gst_rate, ln.supply)]
                row["taxable"] += ln.value
                for p in PARTS:
                    row[p] += getattr(ln, p)
    output_rows, input_rows = _rows(out, ("rate", "supply", "kind")), _rows(inp, ("rate", "supply"))
    note_rows, debit_rows = _rows(cn, ("rate", "supply", "kind")), _rows(dn, ("rate", "supply"))
    output, input_, credited, debited = _totals(output_rows), _totals(input_rows), _totals(note_rows), _totals(debit_rows)
    moves = finance.account_movements(db, tenant_id, [FLAT, *OUTPUT.values(), *INPUT.values()], start, end)
    matches = (all(output[p] - credited[p] == -moves[OUTPUT[p]] and input_[p] - debited[p] == moves[INPUT[p]]
                   for p in PARTS)
               and flat["tax"] - cn_flat["tax"] == -moves[FLAT])
    return {"from": start, "to": end,
            "output": {"rows": output_rows, "totals": output,
                       "flat": {k: v.quantize(CENT) for k, v in flat.items()}},
            "credit_notes": {"rows": note_rows, "totals": credited,
                             "flat": {k: v.quantize(CENT) for k, v in cn_flat.items()}},
            "output_net": {n: output[n] - credited[n] for n in ("taxable", *PARTS)},
            "input": {"rows": input_rows, "totals": input_},
            "debit_notes": {"rows": debit_rows, "totals": debited},
            "input_net": {n: input_[n] - debited[n] for n in ("taxable", *PARTS)},
            "net": {p: output[p] - credited[p] - input_[p] + debited[p] for p in PARTS},
            "accounts": moves, "matches": matches}
