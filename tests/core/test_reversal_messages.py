"""Every refusal on a reversal path has a sentence on screen (roadmap 1.11): each 403, 409 and 422 message that a
reversal, a cancel or a take-off raises, collected from the code, is one the frontend's error map (frontend/src/
errors.ts, KNOWN or PATTERNS) turns into plain language, never the generic "This can't be done right now: ..."."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# the functions a reversal, cancel or take-off runs, by name, and the shared checks they call
ON_THE_PATH = re.compile(r"revers|take_off|unallocate|cancel|_may_reverse|_ensure_reversible")
SHARED = {("finance", "posting_date"), ("inventory", "_in_date_order")}


def raised() -> dict[str, str]:
    """{message (an f-string's fields as "{}"): where}: every DomainError with a 403, 409 or 422 those functions raise."""
    found = {}
    for f in sorted((ROOT / "app" / "modules").glob("*/*.py")):
        module = f.parent.name
        for fn in (n for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))) if isinstance(n, ast.FunctionDef)):
            if not (ON_THE_PATH.search(fn.name) or (module, fn.name) in SHARED):
                continue
            for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
                if getattr(call.func, "id", None) != "DomainError" or len(call.args) < 2:
                    continue
                code, text = call.args[0], call.args[1]
                if not (isinstance(code, ast.Constant) and code.value in (403, 409, 422)):
                    continue
                if isinstance(text, ast.Constant):
                    found[text.value] = f"{module}.{fn.name}"
                elif isinstance(text, ast.JoinedStr):
                    found["".join(v.value if isinstance(v, ast.Constant) else "{}" for v in text.values)] = \
                        f"{module}.{fn.name}"
    return found


def screen_map() -> tuple[set[str], list[re.Pattern]]:
    """errors.ts: the KNOWN messages and the PATTERNS (JavaScript regexes of this simple kind read the same in Python)."""
    ts = (ROOT / "frontend" / "src" / "errors.ts").read_text(encoding="utf-8")
    known_block = ts[ts.index("const KNOWN"):ts.index("};", ts.index("const KNOWN"))]
    known = {m.group(1).replace('\\"', '"') for m in re.finditer(r'^\s*"((?:[^"\\]|\\.)*)":', known_block, re.M)}
    patterns_block = ts[ts.index("const PATTERNS"):ts.index("];", ts.index("const PATTERNS"))]
    patterns = [re.compile(m.group(1)) for m in re.finditer(r"\[/(\^.*?\$)/,", patterns_block)]
    return known, patterns


def test_the_collector_finds_the_reversal_refusals():
    found = raised()
    for message in ("Already reversed", "You cannot reverse your own posting", "This date is in a closed period",
                    "Stock from this posting may already have been used", "Reverse the supplier bills first",
                    "This shipment is invoiced: it needs a credit note (roadmap 1.7)",
                    "Only a posted bill can be reversed (this one is {})", "Cannot cancel an order in status {}"):
        assert message in found, message
    assert len(found) >= 30


def test_every_reversal_refusal_has_a_plain_language_sentence_on_screen():
    known, patterns = screen_map()
    missing = {m: where for m, where in raised().items()
               if m not in known and not any(p.match(m.replace("{}", "posted")) for p in patterns)}
    assert missing == {}
