"""Document numbering: yearly series follow the Indian financial year, April to March (roadmap 1.3)."""
from datetime import date

import pytest

from app.core.numbering import fy_label


@pytest.mark.parametrize("day, label", [
    (date(2026, 4, 1), "2026-27"), (date(2026, 12, 16), "2026-27"), (date(2027, 3, 31), "2026-27"),
    (date(2027, 4, 1), "2027-28"), (date(2026, 1, 1), "2025-26"), (date(2099, 4, 1), "2099-00"),
])
def test_the_financial_year_runs_from_april_to_march(day, label):
    assert fy_label(day) == label


def test_a_yearly_number_fits_the_16_characters_gst_allows():
    assert len(f"SH-{fy_label(date(2026, 12, 16))}-{99999:05d}") == 16
