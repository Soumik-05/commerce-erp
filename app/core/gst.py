"""GST rules (roadmap 1.4): pure functions, no database, used by sales and purchasing (and later invoices, credit
notes and sales channels).

Per line: taxable = qty x unit price, to the paisa. Supplier and place of supply in the same state: CGST and SGST are
each half the tax, computed once (round(taxable x rate / 200)), so they are always equal to the paisa; in different
states IGST is the whole tax (round(taxable x rate / 100)). A document's amounts are the sums of its lines' amounts,
never tax computed on a document total. In a union territory without a legislature the "SGST" half is UTGST: the same
amount, the same rule.

Rounding is ROUND_HALF_UP to the paisa, as invoicing software and a hand calculation do (0.005 -> 0.01); Python's
default (half to even) would round half the ties down and a printed invoice would not match a calculator.

Rates are data, never slabs: GST 2.0 (56th GST Council, from 22 Sep 2025) removed the 12 and 28 % slabs and the main
rates are now 0, 5, 18 and a special 40 %, with special rates such as 0.25 and 3 %. Any rate from 0 to 40 with at most
2 decimals is valid; each document line stores the rate and the tax it was computed with.

Prices are exclusive of GST. Tax-inclusive prices (MRP, marketplaces, Phase 2) will add a function computing
tax = round(gross x rate / (100 + rate)) and taxable = gross - tax, filling the same LineTax."""
import re
from datetime import date
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_RATE = Decimal("40")

# GST state codes that can be a place of supply. Not here: 25 (Daman and Diu, merged into 26 in 2020), 28 (Andhra
# Pradesh before 2014, now 37), 96 (foreign: exports are out of scope) and 99 (Centre jurisdiction).
STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory",
}

_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")   # also the database CHECK's pattern
GSTIN_PATTERN = _GSTIN.pattern
_HSN = re.compile(r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$")
HSN_PATTERN = _HSN.pattern
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def round_paisa(amount: Decimal) -> Decimal:
    """To the paisa, half up."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def valid_rate(rate: Decimal) -> bool:
    """0 to 40 %, at most 2 decimals."""
    return ZERO <= rate <= MAX_RATE and rate == rate.quantize(CENT)


def valid_state(code: str | None) -> bool:
    return code in STATES


def valid_hsn(code: str) -> bool:
    """An HSN (or SAC) code of 4, 6 or 8 digits."""
    return bool(_HSN.match(code))


def supply(supplier_state: str, place_of_supply: str) -> str:
    """intra (CGST + SGST) when both are the same state, else inter (IGST)."""
    for code in (supplier_state, place_of_supply):
        if not valid_state(code):
            raise ValueError(f"not a GST state code: {code!r}")
    return "intra" if supplier_state == place_of_supply else "inter"


@dataclass(frozen=True)
class LineTax:
    taxable: Decimal
    rate: Decimal
    supply: str
    cgst: Decimal
    sgst: Decimal
    igst: Decimal

    @property
    def tax(self) -> Decimal:
        return self.cgst + self.sgst + self.igst

    @property
    def total(self) -> Decimal:
        return self.taxable + self.tax


def line_tax(qty: Decimal, unit_price: Decimal, rate: Decimal, supplier_state: str, place_of_supply: str) -> LineTax:
    """One line's taxable value and tax. ValueError on a rate or state code that is not valid (callers check first and
    answer 422; this is the last line of defence)."""
    return split_tax(qty, unit_price, rate, supply(supplier_state, place_of_supply))


def split_tax(qty: Decimal, unit_price: Decimal, rate: Decimal, kind: str) -> LineTax:
    """line_tax for a supply already decided (intra or inter): an invoice taxes its lines as their order was taxed
    (roadmap 1.5), whatever the company's state is now."""
    if not valid_rate(rate):
        raise ValueError(f"not a GST rate: {rate}")
    if kind not in ("intra", "inter"):
        raise ValueError(f"not a supply: {kind!r}")
    taxable = round_paisa(qty * unit_price)
    if kind == "intra":
        half = round_paisa(taxable * rate / 200)
        return LineTax(taxable, rate, kind, half, half, ZERO)
    return LineTax(taxable, rate, kind, ZERO, ZERO, round_paisa(taxable * rate / 100))


def totals(lines: list[LineTax]) -> dict[str, Decimal]:
    """A document's amounts: the sums of its lines' (net is the taxable value)."""
    out = {k: sum((getattr(ln, k) for ln in lines), ZERO) for k in ("cgst", "sgst", "igst")}
    net = sum((ln.taxable for ln in lines), ZERO)
    tax = out["cgst"] + out["sgst"] + out["igst"]
    return {"net": net, **out, "tax": tax, "total": net + tax}


def credit_note_last_day(invoice_date: date) -> date:
    """The last day a credit note with GST may be issued for an invoice (CGST Act section 34(2)): 30 November after the
    end of the financial year (April to March) the invoice is dated in (the annual return may come earlier: we take 30
    November, roadmap 1.7)."""
    fy_end = invoice_date.year + 1 if invoice_date.month >= 4 else invoice_date.year
    return date(fy_end, 11, 30)


def normalise_gstin(raw: str | None) -> str | None:
    """Upper case without spaces (the same identifier as typed); None for nothing."""
    s = re.sub(r"\s+", "", raw or "").upper()
    return s or None


def gstin_check_char(first14: str) -> str:
    """The GSTIN check character: base-36 digits weighted 1, 2, 1, 2, ...; each product's base-36 digits added; the
    character that brings the sum to a multiple of 36."""
    total = 0
    for i, c in enumerate(first14):
        product = _CHARS.index(c) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    return _CHARS[(36 - total % 36) % 36]


def gstin_problem(gstin: str) -> str | None:
    """None for a valid GSTIN (already normalised), else what is wrong with it."""
    if len(gstin) != 15:
        return "A GSTIN has 15 characters"
    if not _GSTIN.match(gstin):
        return "This is not a GSTIN"
    if not valid_state(gstin[:2]):
        return "This GSTIN's state code is not valid"
    if gstin_check_char(gstin[:14]) != gstin[14]:
        return "This GSTIN's check character is wrong"
    return None


def gstin_state(gstin: str) -> str:
    """The state code a GSTIN is registered in: its first two digits."""
    return gstin[:2]
