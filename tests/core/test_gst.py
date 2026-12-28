"""GST rules (roadmap 1.4), one pure module used by sales and purchasing: per line, the taxable value is qty x price
to the paisa; within a state CGST and SGST are each half the tax, computed once, so always equal; across states IGST
is the whole tax. Every amount rounds half up to the paisa. Rates are data (0 to 40, at most 2 decimals): GST 2.0
removed the 12 and 28 % slabs, so nothing here knows a slab. Also the GSTIN, state code and HSN checks."""
from decimal import Decimal as D

import pytest

from app.core import gst

RATES = [D("0"), D("0.25"), D("3"), D("5"), D("18"), D("40")]


# ---- per-line tax
@pytest.mark.parametrize("qty, price, rate, cgst, igst", [
    ("1", "100.00", "18", "9.00", "18.00"),
    ("3", "33.33", "5", "2.50", "5.00"),          # taxable 99.99: 99.99 x 2.5 % = 2.49975 -> 2.50; x 5 % = 4.9995 -> 5.00
    ("1", "0.10", "5", "0.00", "0.01"),           # 0.0025 -> 0.00 (half of 0.005); 0.005 -> 0.01 half up, not to even
    ("1", "0.30", "5", "0.01", "0.02"),           # 0.0075 -> 0.01; 0.015 -> 0.02
    ("1", "1.00", "0.25", "0.00", "0.00"),        # 0.00125, 0.0025
    ("2", "10.00", "0.25", "0.03", "0.05"),       # 0.025 -> 0.03 half up (to even would give 0.02); 0.05
    ("1", "1000.00", "40", "200.00", "400.00"),
    ("1.5", "99.99", "3", "2.25", "4.50"),        # taxable 149.985 -> 149.99; x 1.5 % = 2.24985 -> 2.25; x 3 % = 4.4997 -> 4.50
    ("4", "250.00", "0", "0.00", "0.00"),
])
def test_line_tax_within_and_across_states(qty, price, rate, cgst, igst):
    intra = gst.line_tax(D(qty), D(price), D(rate), "27", "27")
    assert (intra.cgst, intra.sgst, intra.igst) == (D(cgst), D(cgst), D("0"))
    inter = gst.line_tax(D(qty), D(price), D(rate), "27", "29")
    assert (inter.cgst, inter.sgst, inter.igst) == (D("0"), D("0"), D(igst))
    assert intra.taxable == inter.taxable == (D(qty) * D(price)).quantize(D("0.01"), rounding="ROUND_HALF_UP")
    assert intra.tax == intra.cgst + intra.sgst and inter.tax == inter.igst
    assert intra.total == intra.taxable + intra.tax and inter.total == inter.taxable + inter.tax
    assert (intra.rate, intra.supply, inter.supply) == (D(rate), "intra", "inter")


def test_rounding_is_half_up_to_the_paisa_never_to_even():
    """0.125 rounds to 0.13 (half up), where banker's rounding would give 0.12."""
    assert gst.round_paisa(D("0.125")) == D("0.13")
    assert gst.round_paisa(D("0.135")) == D("0.14")
    assert gst.round_paisa(D("0.1249")) == D("0.12")
    line = gst.line_tax(D("1"), D("2.50"), D("5"), "07", "07")    # 2.50 x 2.5 % = 0.0625 -> 0.06
    assert line.cgst == D("0.06")
    line = gst.line_tax(D("1"), D("5.00"), D("5"), "07", "07")    # 0.125 -> 0.13
    assert line.cgst == line.sgst == D("0.13") and line.tax == D("0.26")   # a paisa over round(5 x 5 %) = 0.25: accepted


@pytest.mark.parametrize("rate", RATES)
def test_cgst_equals_sgst_to_the_paisa_for_every_rate_and_many_amounts(rate):
    for paise in range(1, 2000, 7):
        for qty in (D("1"), D("3"), D("0.3333"), D("12.5")):
            line = gst.line_tax(qty, D(paise) / 100, rate, "33", "33")
            assert line.cgst == line.sgst and line.igst == 0
            assert line.cgst == (line.taxable * rate / 200).quantize(D("0.01"), rounding="ROUND_HALF_UP")
            other = gst.line_tax(qty, D(paise) / 100, rate, "33", "32")
            assert other.igst == (other.taxable * rate / 100).quantize(D("0.01"), rounding="ROUND_HALF_UP")
            assert abs(line.tax - other.tax) <= D("0.01")          # the halves can differ from the whole by a paisa


def test_document_totals_are_sums_of_the_rounded_lines():
    """Mixed rates 0, 5, 18 and 40 % on one order: each line computed on its own, the document adds them up."""
    lines = [gst.line_tax(D(q), D(p), D(r), "27", "27") for q, p, r in
             [("2", "45.00", "0"), ("3", "33.33", "5"), ("1", "199.99", "18"), ("1", "1000.00", "40")]]
    got = gst.totals(lines)
    assert got == {"net": D("1389.98"), "cgst": D("220.50"), "sgst": D("220.50"), "igst": D("0.00"),
                   "tax": D("441.00"), "total": D("1830.98")}
    # per line: 0; 2.50 + 2.50; 18.00 + 18.00 (199.99 x 9 % = 17.9991); 200 + 200
    assert [ln.cgst for ln in lines] == [D("0.00"), D("2.50"), D("18.00"), D("200.00")]
    inter = gst.totals([gst.line_tax(D(q), D(p), D(r), "27", "29") for q, p, r in
                        [("2", "45.00", "0"), ("3", "33.33", "5"), ("1", "199.99", "18"), ("1", "1000.00", "40")]])
    # 0 + 5.00 (4.9995) + 36.00 (35.9982) + 400.00
    assert (inter["igst"], inter["cgst"], inter["tax"], inter["total"]) == (D("441.00"), D("0.00"), D("441.00"), D("1830.98"))
    assert gst.totals([]) == {"net": D("0.00"), "cgst": D("0.00"), "sgst": D("0.00"), "igst": D("0.00"),
                              "tax": D("0.00"), "total": D("0.00")}


@pytest.mark.parametrize("rate", ["-0.01", "40.01", "12.345", "100"])
def test_a_rate_outside_0_to_40_or_with_more_than_2_decimals_is_refused(rate):
    assert not gst.valid_rate(D(rate))
    with pytest.raises(ValueError):
        gst.line_tax(D("1"), D("1"), D(rate), "27", "27")


@pytest.mark.parametrize("rate", ["0", "0.25", "3", "5", "12", "18", "28", "40", "7.5"])
def test_any_rate_from_0_to_40_with_2_decimals_is_data_not_a_slab(rate):
    """12 and 28 are no longer GST slabs, but the module knows no slabs: a rate is whatever the item says."""
    assert gst.valid_rate(D(rate))


def test_a_state_code_must_be_valid_for_either_side():
    with pytest.raises(ValueError):
        gst.line_tax(D("1"), D("1"), D("5"), "27", "25")
    with pytest.raises(ValueError):
        gst.line_tax(D("1"), D("1"), D("5"), "99", "27")


# ---- state codes
def test_state_codes():
    assert gst.valid_state("27") and gst.STATES["27"] == "Maharashtra"
    assert gst.STATES["37"] == "Andhra Pradesh" and gst.STATES["38"] == "Ladakh" and gst.STATES["97"] == "Other Territory"
    for retired in ("25", "28", "99", "96", "00", "39", "7", "007", "", None):
        assert not gst.valid_state(retired)
    assert len(gst.STATES) == 37   # 01-24, 26, 27, 29-38, 97
    assert list(gst.STATES) == sorted(gst.STATES)


# ---- GSTIN
VALID = "27AAPFU0939F1ZV"   # the published example GSTIN (format and check character)


def test_a_published_gstin_is_valid_and_its_check_character_is_computed():
    assert gst.gstin_problem(VALID) is None
    assert gst.gstin_check_char(VALID[:14]) == "V"
    assert gst.gstin_state(VALID) == "27"


def test_every_single_character_change_of_a_gstin_is_caught():
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for i in range(15):
        for c in alphabet:
            if c != VALID[i]:
                bad = VALID[:i] + c + VALID[i + 1:]
                assert gst.gstin_problem(bad) is not None, bad


def test_gstins_built_for_each_state_are_valid():
    for code in gst.STATES:
        body = f"{code}ABCDE1234F1Z"
        assert gst.gstin_problem(body + gst.gstin_check_char(body)) is None


@pytest.mark.parametrize("raw, problem", [
    ("27AAPFU0939F1Z", "A GSTIN has 15 characters"),
    ("27AAPFU0939F1ZVX", "A GSTIN has 15 characters"),
    ("2AAAPFU0939F1ZV", "This is not a GSTIN"),            # state not 2 digits
    ("27AAPF10939F1ZV", "This is not a GSTIN"),            # PAN letters
    ("27AAPFU0939F1YV", "This is not a GSTIN"),            # 14th must be Z
    ("27AAPFU0939F0ZV", "This is not a GSTIN"),            # entity number 1-9 or A-Z
    ("25AAPFU0939F1ZV", "This GSTIN's state code is not valid"),
    ("27AAPFU0939F1ZW", "This GSTIN's check character is wrong"),
])
def test_gstin_problems_are_named(raw, problem):
    assert gst.gstin_problem(raw) == problem


def test_gstins_are_normalised_before_checking():
    assert gst.normalise_gstin("  27aapfu0939f1zv ") == VALID
    assert gst.normalise_gstin("27 AAPFU 0939 F1ZV") == VALID
    assert gst.normalise_gstin("") is None and gst.normalise_gstin("   ") is None and gst.normalise_gstin(None) is None


# ---- HSN
@pytest.mark.parametrize("code, ok", [("1905", True), ("190590", True), ("19059010", True), ("190", False),
                                      ("19059", False), ("1905901", False), ("190590101", False), ("19O5", False),
                                      (" 1905", False), ("", False)])
def test_hsn_codes_have_4_6_or_8_digits(code, ok):
    assert gst.valid_hsn(code) is ok


# ---- credit note time limit (roadmap 1.7)
@pytest.mark.parametrize("invoiced, last", [("2026-04-01", "2027-11-30"), ("2026-12-16", "2027-11-30"),
                                            ("2027-03-31", "2027-11-30"), ("2027-04-01", "2028-11-30")])
def test_a_credit_note_with_gst_comes_by_30_november_after_the_invoices_financial_year(invoiced, last):
    from datetime import date
    assert gst.credit_note_last_day(date.fromisoformat(invoiced)) == date.fromisoformat(last)
