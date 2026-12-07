"""Schema upgrades (Database.migrate) for copies of the app in the wild.

A copy can meet a database that an older or a newer copy made. An older one is upgraded step by step, each step
and its schema_version bump in one transaction, after a copy of the database is kept beside the daily backups. A
newer one is refused with one sentence, and nothing in it changes.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import List, Optional, Set

import pytest

import daybook.__main__ as launcher
from daybook import db
from daybook.context import build_context

V = len(db.MIGRATIONS)          # the schema version this code makes (1)
NEWER = "This database was made by a newer SAM Daybook (version {n}). Use that copy, or ask for the newer version."
WORKING_STEP = "ALTER TABLE days ADD COLUMN extra TEXT;"
FAILING_STEP = "ALTER TABLE days ADD COLUMN extra TEXT; INSERT INTO nope VALUES(1);"
COPY = f"pre_v{V + 1}_2026-11-03.db"        # the copy before the step after V, on the clock fixture's day

_opened: List[db.Database] = []


@pytest.fixture(autouse=True)
def _close_databases():
    yield
    while _opened:
        _opened.pop().close()


def db_file(where: Path) -> Path:
    """where itself when it names a .db file, else the daybook.db in that folder."""
    return where if where.suffix == ".db" else where / "daybook.db"


def open_db(where: Path) -> db.Database:
    """A Database on where's daybook.db, as a launch opens it; closed when the test ends."""
    opened = db.Database(db_file(where))
    _opened.append(opened)
    return opened


def query(where: Path, sql: str) -> list:
    """Rows from a read-only connection of its own: what is committed in the file."""
    with closing(sqlite3.connect(db_file(where).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(sql).fetchall()


def schema_version(where: Path) -> Optional[str]:
    rows = query(where, "SELECT value FROM meta WHERE key='schema_version'")
    return rows[0][0] if rows else None


def columns(where: Path, table: str) -> List[str]:
    return [row[1] for row in query(where, f"PRAGMA table_info({table})")]


def tables(where: Path) -> Set[str]:
    return {row[0] for row in query(where, "SELECT name FROM sqlite_master")}


def marker(where: Path) -> Optional[str]:
    rows = query(where, "SELECT value FROM settings WHERE key='marker'")
    return json.loads(rows[0][0]) if rows else None


def set_marker(where: Path, value: str) -> None:
    """A setting the copy must hold: notes written before the upgrade."""
    with closing(sqlite3.connect(db_file(where))) as conn, conn:
        conn.execute("INSERT INTO settings(key, value) VALUES('marker', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(value),))


def old_database(where: Path, value: str) -> None:
    """A database of this code's schema (version V) with one setting in it, closed again: what a copy of the app
    finds after an update brings a new step."""
    made = db.Database(db_file(where))
    try:
        assert made.migrate() == V
    finally:
        made.close()
    set_marker(where, value)


def set_schema_version(where: Path, version: int) -> None:
    """A database of this code's schema whose stored version says version (a newer copy of the app made it)."""
    made = db.Database(db_file(where))
    try:
        made.migrate()
        made.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
    finally:
        made.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# One transaction per step
# ---------------------------------------------------------------------------

def test_a_failed_step_leaves_the_version_and_the_schema_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [FAILING_STEP])
    opened = open_db(tmp_path)
    with pytest.raises(sqlite3.OperationalError):
        opened.migrate()
    assert schema_version(tmp_path) == str(V) and "extra" not in columns(tmp_path, "days")
    # the connection that ran the step is not left inside it, where its ALTER would still show and the next write
    # would fail
    assert not opened.conn.in_transaction
    assert "extra" not in [row[1] for row in opened.all("PRAGMA table_info(days)")]


def test_a_step_and_its_version_bump_are_one_transaction(tmp_path, monkeypatch):
    # the step's script runs, then its bump fails (a trigger the script made refuses it): nothing of the script stays
    refuses_the_bump = ("CREATE TABLE extra (x); "
                        "CREATE TRIGGER no_bump BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'no bump'); END;")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [refuses_the_bump])
    with pytest.raises(sqlite3.IntegrityError, match="no bump"):
        open_db(tmp_path).migrate()
    assert schema_version(tmp_path) == str(V) and not {"extra", "no_bump"} & tables(tmp_path)


# ---------------------------------------------------------------------------
# A newer database
# ---------------------------------------------------------------------------

def test_a_newer_database_is_refused(tmp_path):
    set_schema_version(tmp_path, 99)
    with pytest.raises(db.NewerDatabase):
        open_db(tmp_path).migrate()
    with pytest.raises(db.NewerDatabase, match=re.escape(NEWER.format(n=99))):
        open_db(tmp_path).migrate(tmp_path / "backups")
    assert issubclass(db.NewerDatabase, RuntimeError)
    assert schema_version(tmp_path) == "99" and not (tmp_path / "backups").exists()     # nothing changed, no copy


def test_build_context_refuses_a_newer_database_and_lets_go_of_it(profile, tmp_path):
    build_context(profile).close()
    set_schema_version(profile.data_dir, 99)
    with pytest.raises(db.NewerDatabase) as refused:
        build_context(profile)
    assert refused.value.version == 99
    # Windows moves a database file only once no connection holds it: the refusal closed its own
    os.replace(profile.db_path, tmp_path / "moved.db")


def test_the_launcher_says_a_newer_database_needs_the_newer_app(profile, monkeypatch):
    # the sentence instead of "could not start", and the database stays as the newer copy left it
    build_context(profile).close()
    set_schema_version(profile.data_dir, 99)
    errors = []
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher, "create_web_app",
                        lambda ctx, preload: pytest.fail("a newer database stops the launch before the web app"))
    assert launcher.serve(profile, free_port(), open_ui=False, started=time.time()) == 1
    assert errors == [NEWER.format(n=99)]
    assert schema_version(profile.data_dir) == "99" and not (profile.data_dir / "backups").exists()


# ---------------------------------------------------------------------------
# A copy before an upgrade
# ---------------------------------------------------------------------------

def test_a_copy_is_kept_before_an_upgrade(tmp_path, monkeypatch, clock):
    old_database(tmp_path, "written before the upgrade")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [WORKING_STEP])
    assert open_db(tmp_path).migrate(tmp_path / "backups") == V + 1
    assert os.listdir(tmp_path / "backups") == [COPY]          # nothing half made beside it
    copy = tmp_path / "backups" / COPY
    assert schema_version(copy) == str(V) and "extra" not in columns(copy, "days")
    assert marker(copy) == "written before the upgrade"
    assert schema_version(tmp_path) == str(V + 1) and "extra" in columns(tmp_path, "days")


def test_a_new_database_needs_no_copy(tmp_path, clock):
    assert open_db(tmp_path).migrate(tmp_path / "backups") == V
    assert open_db(tmp_path).migrate(tmp_path / "backups") == V        # the next start: nothing to upgrade
    assert not (tmp_path / "backups").exists()


def test_one_copy_before_several_steps(tmp_path, monkeypatch, clock):
    old_database(tmp_path, "kept")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [WORKING_STEP, "CREATE TABLE later (x);"])
    assert open_db(tmp_path).migrate(tmp_path / "backups") == V + 2
    assert os.listdir(tmp_path / "backups") == [COPY]
    assert schema_version(tmp_path / "backups" / COPY) == str(V)


def test_a_step_that_failed_is_tried_again_the_same_day_with_a_new_copy(tmp_path, monkeypatch, clock):
    # VACUUM INTO refuses a file that exists: the second try on the same day must not stop at the first copy
    old_database(tmp_path, "first try")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [FAILING_STEP])
    first = open_db(tmp_path)
    with pytest.raises(sqlite3.OperationalError):
        first.migrate(tmp_path / "backups")
    first.close()
    assert os.listdir(tmp_path / "backups") == [COPY] and schema_version(tmp_path) == str(V)
    set_marker(tmp_path, "second try")                 # the older app ran again before the next try
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:V] + [WORKING_STEP])
    assert open_db(tmp_path).migrate(tmp_path / "backups") == V + 1
    assert os.listdir(tmp_path / "backups") == [COPY]
    assert marker(tmp_path / "backups" / COPY) == "second try"


def test_no_upgrade_without_the_copy(tmp_path, monkeypatch, clock):
    old_database(tmp_path, "kept")
    (tmp_path / "backups").write_text("a file where the backups folder goes")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [WORKING_STEP])
    with pytest.raises(OSError):
        open_db(tmp_path).migrate(tmp_path / "backups")
    assert schema_version(tmp_path) == str(V) and "extra" not in columns(tmp_path, "days")


def test_build_context_keeps_the_copy_beside_the_daily_backups(profile, monkeypatch):
    build_context(profile).close()
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [WORKING_STEP])
    ctx = build_context(profile)
    try:
        assert len(ctx.db.install_id()) == 32
    finally:
        ctx.close()
    assert os.listdir(profile.data_dir / "backups") == [COPY]
    assert schema_version(profile.data_dir) == str(V + 1)
