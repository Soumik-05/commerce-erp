"""SQLite (dev only, create_all; the CI fast path) keeps Numeric as binary floating point, so a CHECK that adds or
subtracts amounts refuses correct rows there: 33.33 + 1.66 is 34.989999999999995, not 34.99 (CI run 52265398934, a
tax invoice of 3 x 33.33 answered 500). Such CHECKs are built only on PostgreSQL (`core.db.pg_check`), whose numeric
is exact; the code computes every amount as a Decimal either way."""
import re
import sqlite3

from sqlalchemy import CheckConstraint

import app.registry  # noqa: F401  (every model on Base.metadata)
from app.core.db import Base

ARITHMETIC = re.compile(r"[A-Za-z_)]\s*[-+*/]\s*[A-Za-z_(0-9]")


def _checks():
    for table in Base.metadata.sorted_tables:
        for c in table.constraints:
            if isinstance(c, CheckConstraint):
                yield table.name, c


def test_sqlite_floats_are_why():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE t (a NUMERIC(18,2), b NUMERIC(18,2), s NUMERIC(18,2))")
    c.execute("INSERT INTO t VALUES ('33.33', '1.66', '34.99')")
    assert c.execute("SELECT typeof(a), s = a + b FROM t").fetchone() == ("real", 0)


def test_every_check_doing_arithmetic_on_columns_is_built_only_on_postgresql():
    doing_sums, everywhere = [], []
    for table, c in _checks():
        sql = re.sub(r"'[^']*'", "''", str(c.sqltext))           # not inside string literals (patterns)
        if ARITHMETIC.search(sql):
            doing_sums.append(c.name)
            ddl_if = getattr(c, "_ddl_if", None)
            if ddl_if is None or ddl_if.dialect != "postgresql":
                everywhere.append(f"{table}.{c.name}")
    assert len(doing_sums) >= 9                                     # the guard sees them (finds the 1.4-1.7 ones)
    assert everywhere == [], f"use core.db.pg_check for: {everywhere}"
