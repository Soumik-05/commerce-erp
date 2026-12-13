"""The test harness under pytest -n auto (tests/conftest.py): workers never share a database or drop each other's,
and a test marked `alone` runs with no other test running."""
import secrets
import sqlite3
import threading
import time

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import NullPool

from tests.conftest import (DB_PREFIX, LOCK_CLASS, RUN_ID, TEMPLATE_DB, WORK_DB, WORKER, RunLock,
                            _drop_crashed_runs_databases, pg_url, scratch_db_name)


def test_database_names_carry_this_workers_run_id_and_worker_id():
    for name in (TEMPLATE_DB, WORK_DB, scratch_db_name()):
        assert name.startswith(f"{DB_PREFIX}{RUN_ID}_{WORKER}_") and len(name) <= 63, name   # PostgreSQL's limit


def exists(admin, name):
    return admin.execute(sa.text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar() is not None


def test_cleanup_drops_a_crashed_runs_databases_and_never_a_live_runs(pg_admin, pg_template):
    """A live run, or another worker of this one, holds its run lock; a crashed run's lock is free."""
    dead, live = (f"{secrets.randbelow(2**31):08x}" for _ in range(2))
    names = {"dead": f"{DB_PREFIX}{dead}_gw99_work", "live": f"{DB_PREFIX}{live}_gw98_work"}
    for name in names.values():
        pg_admin.execute(sa.text(f'CREATE DATABASE "{name}"'))
    other = sa.create_engine(pg_url("postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool).connect()
    try:
        other.execute(sa.text("SELECT pg_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": int(live, 16)})
        _drop_crashed_runs_databases(pg_admin)
        assert not exists(pg_admin, names["dead"])
        assert exists(pg_admin, names["live"]) and exists(pg_admin, TEMPLATE_DB)   # live runs, this one too
        # while this worker lives, nobody else can take its run id
        took = other.execute(sa.text("SELECT pg_try_advisory_lock(:c, :k)"), {"c": LOCK_CLASS, "k": int(RUN_ID, 16)})
        assert took.scalar() is False
    finally:
        other.close()   # the "live" run ends; its lock goes with its connection
        pg_admin.execute(sa.text(f'DROP DATABASE IF EXISTS "{names["live"]}" WITH (FORCE)'))


def test_the_run_lock_lets_tests_share_it_and_an_alone_test_have_it_to_itself(tmp_path):
    running, alone, other = (RunLock(tmp_path / "run.lock", wait=0.2) for _ in range(3))
    try:
        running.together()
        other.together()                                     # tests run together
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            alone.alone()                                    # not while any test runs (gives up after 0.2 s here)
        running.release(), other.release()
        alone.alone()                                        # nothing running: it goes
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            running.together()                               # and no test starts while it runs
        alone.release()
        running.together()
        running.release()
    finally:
        for lock in (running, alone, other):
            lock.close()


def test_a_waiting_alone_test_holds_new_tests_back_so_it_is_not_starved(tmp_path):
    path, started = tmp_path / "run.lock", threading.Event()
    running, later = RunLock(path, wait=0.2), RunLock(path, wait=0.2)

    def alone_test():
        lock = RunLock(path, wait=30)
        lock.alone()
        started.set()
        time.sleep(0.2)
        lock.release()
        lock.close()

    try:
        running.together()
        waiter = threading.Thread(target=alone_test)
        waiter.start()
        time.sleep(0.5)                                      # the alone test is waiting for the running one
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            later.together()                                 # a test arriving now waits behind it
        assert not started.is_set()
        running.release()
        waiter.join(30)
        assert started.is_set()
        later.together()                                     # and runs once the alone test is done
        later.release()
    finally:
        running.close(), later.close()
