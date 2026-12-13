"""R24: a business date is the company's own date (finance.today and finance.posting_date, in the company's time zone),
never the machine's. date.today(), a naive datetime.now() and the like read the machine's local clock: UTC on CI, India
on the developer's PC, so between 00:00 and 05:30 in India the two dates differ (CI failed on a test that used
date.today()). This guard fails on any such call in the Python code, and on the UTC-date idiom in the frontend.

Instants stay allowed: datetime.now(timezone.utc) and core.db.utcnow() for timestamps, token and session expiry, the
rolling 24 hours of the PO approval limit. What is refused is a date read from the machine's clock or taken from an
instant (datetime.now(timezone.utc).date() is the date in Greenwich, not the company's)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ["app", "scripts", "tests", "alembic"]          # and the Python files at the top (redteam_probe.py)
LOCAL_TIME = {"localtime", "ctime", "mktime"}            # time functions that read or assume the machine's zone
UTC_DATE_TS = re.compile(r"toISOString\(\)\s*\.\s*(slice|substring|substr|split)\b")

SAMPLE_REFUSED = '''
import datetime
import datetime as dt
import time
from datetime import date, datetime as DT, timezone
from datetime import date as D
from time import localtime as lt
from app.core.db import utcnow
date.today()
D.today()
DT.today()
dt.date.today()
datetime.datetime.today()
DT.now()
DT.now(None)
DT.now(tz=None)
datetime.datetime.now()
DT.utcnow()
dt.datetime.utcfromtimestamp(0)
DT.fromtimestamp(0)
date.fromtimestamp(0)
time.localtime()
time.ctime()
time.mktime(time.gmtime())
time.strftime("%Y-%m-%d")
time.asctime()
lt()
DT.now(timezone.utc).date()
utcnow().date()
finance.clock().date()
'''
SAMPLE_ALLOWED = '''
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from app.core.db import utcnow
datetime.now(timezone.utc)
datetime.now(tz=timezone.utc)
datetime.fromtimestamp(0, timezone.utc)
datetime.fromtimestamp(0, tz=timezone.utc)
utcnow() - timedelta(days=1)
clock().astimezone(ZoneInfo(s.timezone)).date()
finance.today(db, tenant_id)
date(2026, 12, 13) + timedelta(days=30)
date.fromisoformat("2026-12-13")
datetime.fromisoformat("2026-12-13T19:00:00+00:00")
time.time()
time.monotonic()
time.strftime("%Y", time.gmtime())
time.asctime(time.gmtime())
'''


class _Finder:
    """Calls that read the machine's local clock, or take a date from an instant, in one module."""

    def __init__(self, tree: ast.AST):
        self.modules: dict[str, str] = {}    # local name -> "datetime" | "time" (import datetime as dt)
        self.classes: dict[str, str] = {}    # local name -> "date" | "datetime" (from datetime import date as D)
        self.funcs: dict[str, str] = {}      # local name -> a time function (from time import localtime)
        for node in ast.walk(tree):          # every import, wherever it is (tests import inside functions)
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name in ("datetime", "time"):
                        self.modules[a.asname or a.name] = a.name
            elif isinstance(node, ast.ImportFrom) and node.module == "datetime":
                for a in node.names:
                    if a.name in ("date", "datetime"):
                        self.classes[a.asname or a.name] = a.name
            elif isinstance(node, ast.ImportFrom) and node.module == "time":
                for a in node.names:
                    self.funcs[a.asname or a.name] = a.name
        self.found = [(node.lineno, why) for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and (why := self._why(node))]

    def _class(self, node: ast.AST) -> str | None:
        """'date' or 'datetime' when node names one of the datetime module's classes."""
        if isinstance(node, ast.Name):
            return self.classes.get(node.id)
        if (isinstance(node, ast.Attribute) and node.attr in ("date", "datetime") and isinstance(node.value, ast.Name)
                and self.modules.get(node.value.id) == "datetime"):
            return node.attr
        return None

    @staticmethod
    def _zone(call: ast.Call, position: int) -> bool:
        """Whether the call passes a time zone (positionally at position, or tz=) that is not None."""
        given = call.args[position] if len(call.args) > position else next(
            (k.value for k in call.keywords if k.arg == "tz"), None)
        return given is not None and not (isinstance(given, ast.Constant) and given.value is None)

    def _instant(self, call: ast.Call) -> bool:
        """datetime.now(...), utcnow() or clock(): an instant, whose .date() is not the company's date."""
        f = call.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        if name in ("utcnow", "clock"):
            return True
        return isinstance(f, ast.Attribute) and f.attr == "now" and self._class(f.value) == "datetime"

    def _why(self, call: ast.Call) -> str | None:
        f = call.func
        if isinstance(f, ast.Name) and self.funcs.get(f.id) in LOCAL_TIME:
            return f"time.{self.funcs[f.id]}() reads the machine's time zone"
        if not isinstance(f, ast.Attribute):
            return None
        cls = self._class(f.value)
        if cls and f.attr == "today":
            return f"{cls}.today() is the machine's date: use finance.today()"
        if cls == "datetime" and f.attr in ("utcnow", "utcfromtimestamp"):
            return f"datetime.{f.attr}() is naive: use an aware instant"
        if cls == "datetime" and f.attr == "now" and not self._zone(call, 0):
            return "datetime.now() without a time zone is the machine's local time"
        if cls and f.attr == "fromtimestamp" and (cls == "date" or not self._zone(call, 1)):
            return f"{cls}.fromtimestamp() without a time zone is in the machine's local time"
        if isinstance(f.value, ast.Name) and self.modules.get(f.value.id) == "time":
            if f.attr in LOCAL_TIME or (f.attr == "strftime" and len(call.args) < 2) or \
                    (f.attr == "asctime" and not call.args):
                return f"time.{f.attr}() reads the machine's time zone"
        if f.attr == "date" and not call.args and isinstance(f.value, ast.Call) and self._instant(f.value):
            return "the date of an instant is not the company's date: use finance.today()"
        return None


def found_in(source: str) -> list[tuple[int, str]]:
    return _Finder(ast.parse(source)).found


def python_files():
    for top in PYTHON:
        yield from sorted((ROOT / top).rglob("*.py"))
    yield from sorted(ROOT.glob("*.py"))


def test_the_guard_catches_every_way_of_reading_the_machine_clock():
    refused = [n for n, line in enumerate(SAMPLE_REFUSED.splitlines(), 1)
               if line and not line.startswith(("import", "from"))]
    assert sorted(n for n, _ in found_in(SAMPLE_REFUSED)) == refused
    assert found_in(SAMPLE_ALLOWED) == []


def test_no_code_takes_a_date_from_the_machine_clock():
    found = [f"{path.relative_to(ROOT).as_posix()}:{line}: {why}"
             for path in python_files() for line, why in found_in(path.read_text(encoding="utf-8"))]
    assert found == [], "Business dates come from the company's clock (finance.today):\n" + "\n".join(found)


def test_the_frontend_takes_no_utc_date():
    """new Date().toISOString().slice(0, 10) is the date in Greenwich; the company's today is GET /periods."""
    assert UTC_DATE_TS.search('const d = new Date().toISOString().slice(0, 10);')
    found = [f"{path.relative_to(ROOT).as_posix()}:{n}" for path in sorted((ROOT / "frontend" / "src").rglob("*.ts*"))
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if UTC_DATE_TS.search(line)]
    assert found == []
