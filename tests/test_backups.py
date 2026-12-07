"""Daily backups: a copy on this PC every day, plus the copy in the folder Claude reads.

The local copy goes to <data folder>\\backups whether or not a folder for Claude (the mirror) is set, so a
recipient with no mirror still has backups. With a mirror, the same file is copied to its _backups folder.
Each folder keeps its newest 30, and neither copy ever replaces a file. status() is what Settings, App and
the Today banner show; a stale status means the backups have stopped.
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import List

from daybook import backups
from daybook.jobs import Jobs

DAY = "2026-11-03"          # Tue, Nov 3, 2026 (tests/conftest.py)


def opens_as_sqlite(path) -> bool:
    """True when path opens read only as an intact SQLite database that holds the app's blocks table."""
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as con:
        intact = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='blocks'").fetchone()[0]
    return intact and tables == 1


def sync_log_lines(ctx) -> List[str]:
    """Every line of the profile's sync logs (logs_dir/sync_YYYY-MM.log)."""
    lines: List[str] = []
    for path in sorted(Path(ctx.profile.logs_dir).glob("sync_*.log")):
        lines += path.read_text(encoding="utf-8").splitlines()
    return lines


def raiser(exc):
    def fn(*args):
        raise exc
    return fn


def plant_old_backups(folder: Path) -> None:
    """32 dated backups, Sep 1 to Oct 2, 2026, and one file that is not a backup."""
    folder.mkdir(parents=True)
    for i in range(32):
        (folder / f"daybook_2026-{9 + (i >= 30):02d}-{(i % 30) + 1:02d}.db").write_bytes(b"old")
    (folder / "notes.txt").write_text("keep me", encoding="utf-8")


def dated(folder: Path) -> List[str]:
    return sorted(p.name for p in folder.iterdir() if backups.BACKUP_RE.match(p.name))


# ---------------------------------------------------------------------------
# The local copy and the copy in the folder Claude reads
# ---------------------------------------------------------------------------

def test_a_local_backup_is_made_without_a_mirror(fresh_ctx, clock):
    r = fresh_ctx.backups.backup_if_due()
    assert r["result"] == "created" and r["mirror"] == "off"
    assert Path(r["local"]) == fresh_ctx.profile.data_dir / "backups" / "daybook_2026-11-03.db"
    assert opens_as_sqlite(r["local"])


def test_the_mirror_gets_a_copy_when_set(ctx, clock):
    r = ctx.backups.backup_if_due()
    assert r["mirror"] == "created"
    copy = Path(ctx.settings.get("mirror_root")) / "_backups" / "daybook_2026-11-03.db"
    assert copy.read_bytes() == Path(r["local"]).read_bytes()
    # last_backup_date keeps meaning the copy in the folder Claude reads (what older code reads)
    assert ctx.settings.get("last_backup_date") == ctx.settings.get("last_local_backup_date") == DAY


def test_the_copy_for_claude_backs_off_to_an_hour_and_the_pc_copy_never_waits(ctx, tmp_path, clock):
    """the copy in the folder Claude reads follows the mirror's backoff (3 failed tries, then hourly);
    today's copy on this PC is due whatever the mirror does."""
    ctx.settings.set("mirror_root", str(tmp_path / "missing" / "Daybook"))
    for _ in range(2):
        assert ctx.backups.backup_if_due()["mirror"] == "failed"
        assert ctx.backups.due() is True              # the 10-minute retry still tries
    assert ctx.backups.backup_if_due()["mirror"] == "failed"
    assert ctx.backups.due() is False                 # 3 failed tries: wait an hour
    errors = sum("\tbackup\terror\t" in line for line in sync_log_lines(ctx))
    clock.advance(days=1)
    assert ctx.backups.due() is True                  # a new day: the copy on this PC never waits
    r = ctx.backups.backup_if_due()
    assert r["result"] == "created" and r["mirror"] == "failed"
    assert ctx.backups.due() is False
    assert sum("\tbackup\terror\t" in line for line in sync_log_lines(ctx)) == errors + 1
    assert ctx.backups._mirror_retry_at - time.monotonic() > backups.MIRROR_BACKOFF_S - 60
    ctx.backups._mirror_retry_at = time.monotonic() - 1
    assert ctx.backups.due() is True                  # the hour is up
    (tmp_path / "missing").mkdir()                    # the drive is back
    assert ctx.backups.backup_if_due()["mirror"] == "created" and ctx.backups.due() is False
    clock.advance(days=1)
    (tmp_path / "missing" / "Daybook").rename(tmp_path / "moved")
    (tmp_path / "missing").rmdir()
    ctx.backups.backup_if_due()
    assert ctx.backups.due() is True                  # one failure after it worked: the 10-minute retry again


def test_an_unreachable_mirror_keeps_the_local_backup_and_says_why(ctx, tmp_path, clock):
    ctx.settings.set("mirror_root", str(tmp_path / "missing" / "Daybook"))
    r = ctx.backups.backup_if_due()
    assert (r["result"], r["mirror"]) == ("created", "failed") and ctx.backups.status()["mirror_error"]
    assert Path(r["local"]).is_file() and not (tmp_path / "missing").exists()
    assert r["detail"] == ctx.backups.status()["mirror_error"]
    assert any("\tbackup\terror\t" in line for line in sync_log_lines(ctx))
    assert ctx.backups.due() is True                  # the copy for Claude is still missing: jobs try again
    (tmp_path / "missing").mkdir()                    # the drive is back
    again = ctx.backups.backup_if_due()
    assert (again["result"], again["mirror"]) == ("exists", "created")
    status = ctx.backups.status()
    assert (status["mirror_last_date"], status["mirror_error"]) == (DAY, None) and ctx.backups.due() is False


def test_once_a_day_and_the_newest_30_are_kept(fresh_ctx, clock):     # ported from test_mirror.py:204-227
    folder = fresh_ctx.profile.data_dir / "backups"
    plant_old_backups(folder)
    r = fresh_ctx.backups.backup_if_due()
    made = Path(r["local"])
    assert r["result"] == "created" and made == folder / "daybook_2026-11-03.db" and made.stat().st_size > 0
    names = dated(folder)
    assert len(names) == 30 and names[-1] == "daybook_2026-11-03.db"
    assert names[0] == "daybook_2026-09-04.db"            # the three oldest went
    assert (folder / "notes.txt").exists()
    again = fresh_ctx.backups.backup_if_due()             # once a day
    assert (again["result"], again["local"]) == ("exists", str(made))
    assert fresh_ctx.settings.get("last_local_backup_date") == DAY
    assert list(Path(fresh_ctx.profile.tmp_dir).glob("backup_*")) == []
    assert opens_as_sqlite(made)
    clock.advance(days=1)
    assert fresh_ctx.backups.backup_if_due()["local"] == str(folder / "daybook_2026-11-04.db")


def test_the_copy_in_the_mirror_keeps_the_newest_30(ctx, clock):
    folder = Path(ctx.settings.get("mirror_root")) / "_backups"
    plant_old_backups(folder)
    assert ctx.backups.backup_if_due()["mirror"] == "created"
    names = dated(folder)
    assert len(names) == 30 and names[0] == "daybook_2026-09-04.db" and names[-1] == "daybook_2026-11-03.db"
    assert (folder / "notes.txt").exists()
    assert sum("\tprune\tdeleted\t" in line for line in sync_log_lines(ctx)) == 3


def test_a_backup_never_replaces_a_file(ctx, clock):
    local = ctx.profile.data_dir / "backups" / "daybook_2026-11-03.db"
    copy = Path(ctx.settings.get("mirror_root")) / "_backups" / "daybook_2026-11-03.db"
    for path in (local, copy):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"mine")
    r = ctx.backups.backup_if_due()
    assert (r["result"], r["local"], r["mirror"]) == ("exists", str(local), "exists")
    assert local.read_bytes() == copy.read_bytes() == b"mine"
    assert ctx.settings.get("last_local_backup_date") == ctx.settings.get("last_backup_date") == DAY


def test_no_folder_for_claude_means_no_copy_and_nothing_in_the_sync_log(fresh_ctx, clock):
    r = fresh_ctx.backups.backup_if_due()
    assert (r["result"], r["mirror"], r["detail"]) == ("created", "off", "")
    assert sync_log_lines(fresh_ctx) == []
    assert not fresh_ctx.settings.is_stored("last_backup_date")
    assert not fresh_ctx.settings.is_stored("mirror_backup_error")


def test_a_failed_local_backup_says_why_and_counts_as_due(fresh_ctx, clock, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(fresh_ctx.db, "vacuum_into", raiser(sqlite3.OperationalError("database or disk is full")))
        r = fresh_ctx.backups.backup_if_due()
    assert r == {"result": "failed", "local": None, "mirror": "off", "detail": "database or disk is full"}
    status = fresh_ctx.backups.status()
    assert (status["last_date"], status["error"], status["stale"]) == (None, "database or disk is full", True)
    assert fresh_ctx.backups.due() is True
    assert list(Path(fresh_ctx.profile.tmp_dir).glob("backup_*")) == []
    assert not list((fresh_ctx.profile.data_dir / "backups").glob("daybook_*"))
    assert fresh_ctx.backups.backup_if_due()["result"] == "created"       # the next try works
    status = fresh_ctx.backups.status()
    assert (status["last_date"], status["error"], status["stale"]) == (DAY, None, False)


def test_due_until_today_has_a_local_copy_and_a_copy_in_the_mirror(fresh_ctx, tmp_path, clock):
    assert fresh_ctx.backups.due() is True
    fresh_ctx.backups.backup_if_due()
    assert fresh_ctx.backups.due() is False                 # no folder for Claude: the local copy is enough
    fresh_ctx.settings.set("mirror_root", str(tmp_path / "Daybook"))
    assert fresh_ctx.backups.due() is True                  # a folder for Claude was set today
    r = fresh_ctx.backups.backup_if_due()
    assert (r["result"], r["mirror"]) == ("exists", "created") and fresh_ctx.backups.due() is False
    clock.advance(days=1)
    assert fresh_ctx.backups.due() is True


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def test_status_before_and_after_the_first_backup(fresh_ctx, clock):
    folder = fresh_ctx.profile.data_dir / "backups"
    assert (backups.KEEP, backups.STALE_DAYS) == (30, 2) and fresh_ctx.backups.folder() == folder
    empty = {"last_date": None, "folder": str(folder), "error": None, "mirror_last_date": None,
             "mirror_error": None, "stale": False}
    assert fresh_ctx.backups.status() == empty               # a new install before its first backup
    fresh_ctx.backups.backup_if_due()
    assert fresh_ctx.backups.status() == dict(empty, last_date=DAY)


def test_status_is_stale_after_2_days(fresh_ctx, clock):
    fresh_ctx.backups.backup_if_due()
    clock.advance(days=3)
    assert fresh_ctx.backups.status()["stale"] is True


def test_two_days_without_a_backup_is_not_stale_yet(fresh_ctx, clock):
    fresh_ctx.backups.backup_if_due()
    clock.advance(days=2)
    assert fresh_ctx.backups.status()["stale"] is False


def test_an_old_backup_is_stale_only_once_this_run_has_tried(fresh_ctx, clock, monkeypatch):
    """At launch the window asks for the status seconds before the startup backup runs. A backup from Tuesday
    read the next Monday is not stale until this run has tried, or an earlier try failed."""
    fresh_ctx.backups.backup_if_due()                       # Tue, Nov 3
    clock.advance(days=6)                                   # Mon, Nov 9: the app was not running in between
    relaunched = backups.Backups(fresh_ctx)
    assert relaunched.status()["stale"] is False
    with monkeypatch.context() as m:
        m.setattr(fresh_ctx.db, "vacuum_into", raiser(OSError(28, "No space left on device")))
        assert relaunched.backup_if_due()["result"] == "failed"
    assert relaunched.status()["stale"] is True
    again = backups.Backups(fresh_ctx)                      # the next launch remembers the failed try
    assert again.status()["stale"] is True
    assert again.backup_if_due()["result"] == "created" and again.status()["stale"] is False


# ---------------------------------------------------------------------------
# Jobs and the API
# ---------------------------------------------------------------------------

def test_the_startup_jobs_back_up_a_new_install(fresh_ctx, clock):
    jobs = fresh_ctx.jobs = Jobs(fresh_ctx)
    try:
        jobs.run_startup().join(60)
        steps = {s["name"]: s for s in jobs.status()["startup"]["steps"]}
        assert steps["backup"]["result"] == "ok", steps["backup"]
        assert (fresh_ctx.profile.data_dir / "backups" / "daybook_2026-11-03.db").is_file()
        assert fresh_ctx.backups.due() is False
    finally:
        jobs.stop(flush=False, timeout=5)
        fresh_ctx.jobs = None


def test_bootstrap_and_settings_carry_the_backup_status(fresh_client, fresh_ctx, clock):
    fresh_ctx.backups.backup_if_due()
    boot = fresh_client.get("/api/bootstrap").json()["backup"]
    assert boot == fresh_ctx.backups.status() and boot["last_date"] == DAY
    assert fresh_client.get("/api/settings").json()["backup"] == boot


def test_open_backups_opens_the_folder_on_this_pc(client, ctx, monkeypatch, clock):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path), raising=False)
    assert client.post("/api/open", json={"target": "backups"}).status_code == 404      # none made yet
    ctx.backups.backup_if_due()
    folder = str(ctx.profile.data_dir / "backups")
    assert client.post("/api/open", json={"target": "backups"}).json()["path"] == folder
    assert opened == [folder]
