"""The journal screen names every kind of journal entry the API writes, and offers each one in its filter: the keys
of KINDS in frontend/src/pages/Ledgers.tsx are exactly finance's JOURNAL_REF_TYPES (a new kind needs its label)."""
import re
from pathlib import Path

from app.modules.finance.models import JOURNAL_REF_TYPES

ROOT = Path(__file__).resolve().parents[2]


def screen_kinds() -> set[str]:
    tsx = (ROOT / "frontend" / "src" / "pages" / "Ledgers.tsx").read_text(encoding="utf-8")
    start = tsx.index("const KINDS")
    block = tsx[start:tsx.index("};", start)]
    return set(re.findall(r"\b([A-Z][A-Z_]+):\s*\"", block))


def test_the_journal_screen_labels_every_kind_of_entry():
    assert screen_kinds() == set(JOURNAL_REF_TYPES)
